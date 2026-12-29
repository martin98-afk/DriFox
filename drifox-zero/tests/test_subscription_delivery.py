"""宿主仍持有已入队投递时，退订应立即释放回调和检查器。"""

import unittest
from types import SimpleNamespace
from weakref import ref

from drifox_zero.capabilities.providers._subscriptions import listen
from drifox_zero.capabilities.registry import CapabilityRegistry


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        registry = CapabilityRegistry()
        self.addCleanup(registry.clear)
        self.ctx = SimpleNamespace(registry=registry, plugin="demo", surface="ui")

    def test_disconnect_clears_queued_targets_even_on_error(self):
        class Owner:
            def check(self):
                pass

            def receive(self, value):
                return value

        owner = Owner()
        weak = ref(owner)
        self.ctx.check_access = owner.check
        queued = []

        def connect(deliver):
            queued.append(deliver)

            def disconnect():
                self.assertIsNone(deliver("late"))
                raise RuntimeError("offline")

            return disconnect

        close = listen(self.ctx, "events", owner.receive, connect)
        assert close is not None
        self.assertEqual(queued[0](value="ok"), "ok")
        del owner, self.ctx.check_access
        with self.assertRaisesRegex(RuntimeError, "offline"):
            close()
        close()
        self.assertIsNone(weak())
        self.assertIsNone(queued[0]("stale"))
        self.assertFalse(self.ctx.registry._effects)

    def test_queued_delivery_rechecks_and_release_is_idempotent(self):
        allowed = True
        events = []
        queued = []

        def check():
            if not allowed:
                raise PermissionError

        def connect(deliver):
            queued.append(deliver)
            return lambda: events.append("closed")

        self.ctx.check_access = check
        close = listen(self.ctx, "events", events.append, connect)
        assert close is not None
        queued[0]("first")
        allowed = False
        queued[0]("denied")
        self.ctx.registry.release_plugin("demo")
        allowed = True
        close()
        queued[0]("late")
        self.assertEqual(events, ["first", "closed"])
