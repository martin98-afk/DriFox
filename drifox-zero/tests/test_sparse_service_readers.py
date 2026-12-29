"""相同授权集共享规格，不同授权集都要收到后续注册与撤销。"""

import gc
import unittest
from unittest.mock import patch
from weakref import ref

from drifox_zero.capabilities.registry import CapabilityRegistry


class SparseReaderTests(unittest.TestCase):
    def setUp(self):
        self.registry = CapabilityRegistry()
        self.addCleanup(self.registry.clear)

    def pool(self, *ids):
        return self.registry.build_pool(plugin="reader", host=None, surface="tool", declared=ids)

    def test_promote_and_revoke_after_eviction(self):
        reg = self.registry
        with patch("drifox_zero.capabilities.registry._CACHE_MAX", 1):
            first = self.pool("session.read")
            second = self.pool("session.read", "agent.read")
            self.assertEqual(len(reg._service_users["tool", "session.read"]), 2)
            reg.register("session.read", lambda _: "first", surface="tool")
            self.assertEqual(first["session.read"], "first")
            self.assertEqual(second["session.read"], "first")
            reg.unregister("session.read", surface="tool")
            self.assertNotIn("session.read", first)
            self.assertNotIn("session.read", second)
            reg.register("agent.read", lambda _: "other", surface="tool")
            self.assertNotIn("agent.read", first)
            self.assertEqual(second["agent.read"], "other")
            reg.register("session.read", lambda _: "second", surface="tool")
            self.assertEqual(first["session.read"], "second")
            self.assertEqual(second["session.read"], "second")

    def test_empty_to_empty_refresh_tracks_the_new_spec(self):
        reg = self.registry
        pool = self.pool("session.read", "agent.read")
        reg.register("session.read", lambda _: "short-lived", surface="tool")
        reg.unregister("session.read", surface="tool")
        self.assertNotIn("session.read", pool)
        self.assertFalse(pool._spec.stale)
        reg.register("agent.read", lambda _: "ready", surface="tool")
        self.assertEqual(pool["agent.read"], "ready")

    def test_evicted_reader_does_not_keep_its_declarations_alive(self):
        reg = self.registry
        with patch("drifox_zero.capabilities.registry._CACHE_MAX", 1):
            old = self.pool("session.read", "agent.read")
            old_spec = ref(old._spec)
            current = self.pool("session.read")
            del old
            gc.collect()
            self.assertIsNone(old_spec())
            self.assertNotIn(("tool", "agent.read"), reg._service_users)
            self.assertEqual(len(reg._service_users["tool", "session.read"]), 1)
            reg.register("session.read", lambda _: "live", surface="tool")
            self.assertEqual(current["session.read"], "live")
