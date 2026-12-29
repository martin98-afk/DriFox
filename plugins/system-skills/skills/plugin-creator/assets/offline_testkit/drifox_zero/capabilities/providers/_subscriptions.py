"""一次订阅只摘除自己的连接。已排队的回调在交付前再次核对权限。"""

from collections.abc import Callable
from typing import Any

from drifox_zero.capabilities.injection import BoundResource


class _Delivery:
    """排队的投递可以晚于退订。回调和授权检查同取同放，避免队列留住旧插件。"""

    __slots__ = ("target", "__weakref__")

    def __init__(self, callback: Callable, check: Callable | None):
        self.target: tuple[Callable, Callable | None] | None = (callback, check)

    def __call__(self, /, *args, **kwargs):
        target = self.target
        if target is None:
            return
        callback, check = target
        if check:
            try:
                check()
            except PermissionError:
                return
        return callback(*args, **kwargs) if kwargs else callback(*args)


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

    deliver = _Delivery(callback, check)
    disconnect = connect(deliver)
    if disconnect is None:
        return None

    def stop():
        deliver.target = None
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
