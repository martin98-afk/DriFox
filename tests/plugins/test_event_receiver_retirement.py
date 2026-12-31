"""界面监听者注销只影响原注册，弱引用无需再次发布即可释放。"""

import gc
import weakref

from plugins.foundation.infra.ui_event_bus import UIEventBus


def test_discarded_receivers_leave_even_quiet_events():
    class Receiver:
        def update(self, payload):
            raise AssertionError("不应调用已销毁监听者")

    bus = UIEventBus()
    for _ in range(500):
        bus.subscribe("quiet", Receiver().update, "owner")
    gc.collect()
    assert not bus._subs
    bus.unsubscribe_plugin("owner")


def test_first_callback_can_destroy_next_receiver():
    seen = []

    class Receiver:
        def update(self, payload):
            seen.append(payload)

    bus = UIEventBus()
    owners = [Receiver()]
    bus.subscribe("refresh", lambda _: owners.clear())
    bus.subscribe("refresh", owners[0].update)
    bus.publish("refresh")
    assert not seen
    assert bus.subscriptions() == {"refresh": 1}


def test_recursive_publish_and_retire_replaced_callbacks():
    seen = []
    bus = UIEventBus()

    def first(payload):
        if not payload.get("inner"):
            bus.unsubscribe_plugin("old")
            bus.subscribe("refresh", seen.append, "new")
            bus.publish("refresh", inner=True)

    bus.subscribe("refresh", first)
    bus.subscribe("refresh", seen.append, "old")
    bus.subscribe("other", seen.append, "old")
    bus.publish("refresh")
    bus.publish("other")
    assert seen == [{"inner": True}]
    bus.unsubscribe_plugin("new")
    bus.unsubscribe("refresh", first)
    assert not bus._subs


def test_duplicate_unhashable_callbacks_and_bound_receivers():
    seen = []

    class Receiver:
        __hash__ = None

        def __call__(self, payload):
            seen.append("object")

        def update(self, payload):
            seen.append("method")

    receiver = Receiver()
    bus = UIEventBus()
    for name in ("left", "right"):
        bus.subscribe("evt", receiver.update, name)
        bus.subscribe("evt", receiver, name)
    bus.unsubscribe("evt", receiver)
    bus.publish("evt")
    assert seen == ["method", "method"]
    bus.unsubscribe_plugin("left")
    ref = weakref.ref(bus)
    del bus
    gc.collect()
    assert ref() is None


def test_retired_method_implementation_does_not_keep_registrations():
    class Receiver:
        def update(self, payload):
            pass

    bus = UIEventBus()
    owner = Receiver()
    bus.subscribe("quiet", owner.update, "plugin")
    del Receiver.update
    gc.collect()
    assert not bus.subscriptions() and not bus._plugins
