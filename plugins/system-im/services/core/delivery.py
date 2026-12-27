"""平台事件循环消费单轮输出。命令和非流式正文由 MessageHandler 统一发送。"""

import asyncio
from time import monotonic

from loguru import logger

from .attachments import _extract_markdown_files, _extract_markdown_images


async def deliver(service, platform, chat_id, queue, future):
    adapter = service._manager.get_adapter(platform) if service._manager else None
    stream_key = None
    chunks = []
    visible = []
    last_push = 0.0
    updating = True
    while (event := await queue.get()) is not None:
        kind = event["type"]
        if kind == "run_started":
            try:
                if adapter and adapter.supports_streaming(chat_id):
                    stream_key = await asyncio.wait_for(adapter.start_stream(chat_id), 10)
            except Exception as exc:
                logger.warning(f"[Gateway] 开启流式回复失败: {exc}")
            if not stream_key:
                await service._send_message(platform, chat_id, "🤔 正在思考，请稍候...")
            continue
        if kind == "stream_chunk":
            chunks.append(event["text"])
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

    result = future.result()
    if isinstance(result, str):
        if not stream_key:
            return result
        final = result or "已停止本次回复。"
    elif result["type"] == "run_stopped":
        final = "已停止本次回复。"
    elif not result.get("ok"):
        final = "❌ " + (result.get("error") or "会话执行失败")
    else:
        final = result.get("response") or "".join(chunks) or "抱歉，我没有生成有效回复，请重试。"
        final, images = _extract_markdown_images(final)
        final, files = _extract_markdown_files(final)
        if images or files:
            await service._deliver_attachments(platform, chat_id, images, files)
            final = final.strip() or ("附件已发送。" if stream_key else "")

    if stream_key:
        try:
            sent = await asyncio.wait_for(adapter.finish_stream(stream_key, final), 15)
            if sent and sent.success:
                return ""
        except Exception as exc:
            logger.warning(f"[Gateway] 流式回复收尾失败: {exc}")
    return final
