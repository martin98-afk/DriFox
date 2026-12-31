"""平台事件循环消费单轮输出。命令和非流式正文由 MessageHandler 统一发送。"""

import asyncio
from time import monotonic

from loguru import logger

from .attachments import split_reply


# 非流式平台没有可原地更新的卡片。短请求只发一次思考提示，长任务按时间汇报。
_FIRST_PROGRESS = 20
_PROGRESS_INTERVAL = 60


async def deliver(service, platform, chat_id, queue, future, receipt=None):
    adapter = service._manager.get_adapter(platform) if service._manager else None
    stream_key = None
    chunks = []
    visible = []
    last_push = 0.0
    updating = True
    completed = 0
    started = None
    notices = None

    async def notify(text):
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
                try:
                    if adapter and adapter.supports_streaming(chat_id):
                        stream_key = await asyncio.wait_for(adapter.start_stream(chat_id), 10)
                except Exception as exc:
                    logger.warning(f"[Gateway] 开启流式回复失败: {exc}")
                if not stream_key:
                    started = monotonic()
                    notices = asyncio.create_task(report(initial=True), eager_start=True)
                continue
            if kind == "tool_finished":
                completed += 1
            if not stream_key and kind != "stream_chunk":
                continue
            if kind == "stream_chunk":
                chunks.append(event["text"])
                if stream_key:
                    visible.append(event["text"])
            elif kind == "tool_started":
                visible.append(f"\n\n🔧 {event['name']}…")
            elif kind == "tool_finished":
                visible.append(f"\n\n✅ {event['name']} 完成")
            if not stream_key or not updating or (kind == "stream_chunk" and monotonic() - last_push < 0.3):
                continue
            last_push = monotonic()
            try:
                updating = await asyncio.wait_for(adapter.update_stream(stream_key, "".join(visible)), 10)
            except Exception as exc:
                logger.debug(f"[Gateway] 跳过流式更新: {exc}")

    finally:
        await stop_notices()

    result = future.result()
    if isinstance(result, str):
        if receipt and receipt.sid:
            receipt.end_without_body("execution_failed" if result else "stopped")
        if not stream_key:
            return result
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
            await service._deliver_attachments(platform, chat_id, images, files)
            final = final.strip() or ("附件已发送。" if stream_key else "")

    if stream_key:
        try:
            sent = await asyncio.wait_for(adapter.finish_stream(stream_key, final), 15)
            if sent and (sent.success or getattr(sent, "message_id", None)):
                # 已提交部分正文时全量回退会重复首段。保留失败记录，由用户明确补发。
                if receipt:
                    receipt.finish(sent.success)
                if not sent.success:
                    logger.warning("[Gateway] {} 正文仅部分提交，请核对后补发", platform)
                return ""
        except Exception as exc:
            logger.warning(f"[Gateway] 流式回复收尾失败: {exc}")
    return final
