"""协议结束校验独立于已被运行中宿主加载的流式事件契约，支持传输插件热更新。"""

from collections.abc import Iterable

from app.plugins.contracts.stream_sink import StreamEvent, StreamInterruptedError


def require_stream_finish(events: Iterable[StreamEvent]) -> Iterable[StreamEvent]:
    """传输器收到部分内容后，网络 EOF 不能替代协议的结束标记。"""
    started = finished = False
    for event in events:
        started = True
        if event.type == "finish":
            finished = True
        yield event
    if started and not finished:
        raise StreamInterruptedError("[连接中断] 模型响应缺少结束标记，已收到的内容可能不完整。")
