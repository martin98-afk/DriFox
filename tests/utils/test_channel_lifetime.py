"""频繁开关 UI 后，通知通道仅保留仍存活的接收者。"""

import gc
import weakref
from functools import partial, wraps

from plugins.foundation.infra import dispatch


def test_released_receivers_leave_channel_even_without_notification():
    channel = dispatch.Channel()
    seen = []

    class Row:
        def refresh(self):
            seen.append(self)

    live = Row()
    channel.connect(live.refresh)
    for _ in range(500):
        channel.connect(Row().refresh)
    gc.collect()
    assert len(channel._listeners) == 1
    channel.emit("theme")
    assert seen == [live]
    ref = weakref.ref(channel)
    del channel
    gc.collect()
    assert ref() is None


def test_listener_order_cancellation_and_argument_limits(monkeypatch):
    channel = dispatch.Channel()
    seen, queued = [], []
    monkeypatch.setattr(dispatch, "post", queued.append)

    class Row:
        def first(self, name, /, optional=0):
            seen.append((name, optional))
            channel.disconnect(cancelled)

        def variadic(self, *args):
            seen.append(args)

        @staticmethod
        def static(name):
            seen.append(name)

    @wraps(Row.static)
    def decorated(*args):
        seen.append(args)

    row = Row()
    channel.connect(row.first)
    cancelled = channel.connect(row.static)
    channel.connect(row.variadic)
    channel.connect(decorated)
    channel.connect(partial(seen.append, "done"))
    later = channel.connect(row.first, mode="queued")
    channel.emit("x", 2, 3)
    assert len(queued) == 1
    channel.disconnect(later)
    queued.pop()()
    assert seen == [("x", 2), ("x", 2, 3), ("x",), "done"]
    channel.disconnect(row.variadic)
    assert not channel.has_listeners(row.variadic)
    channel.disconnect()
    assert not channel.has_listeners()
