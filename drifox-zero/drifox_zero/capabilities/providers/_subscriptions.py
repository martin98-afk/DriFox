"""一次订阅只摘除自己的连接。已排队的回调在交付前再次核对权限。"""

from collections.abc import Callable
from typing import Any

from drifox_zero.capabilities.injection import BoundResource


class _Subscription:
    """排队的投递可以晚于退订。回调和授权检查同取同放，避免队列留住旧插件。"""

    __slots__ = ("target", "disconnect")

    def __init__(self, callback: Callable, check: Callable | None):
        self.target: tuple[Callable, Callable | None] | None = (callback, check)
        self.disconnect: Callable | None = None

    def stop(self):
        self.target = None
        disconnect, self.disconnect = self.disconnect, None
        if disconnect is not None:
            disconnect()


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

    subscription = _Subscription(callback, check)

    def deliver(*args, **kwargs):
        target = subscription.target
        if target is None:
            return
        current, guard = target
        if guard:
            try:
                guard()
            except PermissionError:
                return
        return current(*args, **kwargs) if kwargs else current(*args)

    subscription.disconnect = connect(deliver)
    if subscription.disconnect is None:
        return None

    try:
        return BoundResource(ctx, cap_id, subscription.stop).close
    except Exception:
        # connect 可能同步触发插件卸载或提供者替换。
        subscription.stop()
        raise


def listen_bus(ctx, cap_id, bus, event, callback):
    def connect(deliver):
        bus.subscribe(event, deliver, plugin_name=ctx.plugin or None)
        return lambda: bus.unsubscribe(event, deliver)

    return listen(ctx, cap_id, callback, connect)
