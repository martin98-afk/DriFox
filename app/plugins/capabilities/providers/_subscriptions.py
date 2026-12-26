"""一次订阅只摘除自己的连接。已排队的回调在交付前再次核对权限。"""

from collections.abc import Callable
from typing import Any

from app.plugins.capabilities.injection import BoundResource


def listen(
    ctx: Any,
    cap_id: str,
    callback: Callable,
    connect: Callable[[Callable], Callable[[], object] | None],
) -> Callable[[], None] | None:
    if not callable(callback):
        raise TypeError("订阅需要可调用对象")
    check = getattr(ctx, "check_access", None)
    if check:
        check()

    recipient: Callable | None = callback

    def deliver(*args, **kwargs):
        current = recipient
        if current is None:
            return
        if check:
            try:
                check()
            except PermissionError:
                return
        return current(*args, **kwargs)

    disconnect = connect(deliver)
    if disconnect is None:
        return None

    def stop():
        nonlocal recipient
        recipient = None
        disconnect()

    try:
        return BoundResource(ctx, cap_id, stop).close
    except Exception:
        # connect 可能同步触发插件卸载或提供者替换。
        stop()
        raise


def listen_bus(ctx, cap_id, bus, event, callback):
    def connect(deliver):
        bus.subscribe(event, deliver, plugin_name=ctx.plugin or None)
        return lambda: bus.unsubscribe(event, deliver)

    return listen(ctx, cap_id, callback, connect)
