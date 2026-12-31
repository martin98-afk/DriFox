"""服务清单复核和能力池退役只访问相关绑定。"""

import gc
import unittest
from unittest.mock import patch
from weakref import ref

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.distribution import primary_surface

READ = "service.store:read"
WRITE = "service.store:write"


class BindingRetirementTests(unittest.TestCase):
    def setUp(self):
        self.registry = CapabilityRegistry()
        self.addCleanup(self.registry.clear)

    def test_unregister_all_surfaces_without_scanning_unrelated_services(self):
        class PointLookups(dict):
            def __iter__(self):
                raise AssertionError("注销单项不应遍历全部能力")

            keys = items = values = __iter__

        reg = self.registry
        for side in ("default", "tool", "custom"):
            reg.register(READ, lambda _: 1, surface=side)
            reg.register(WRITE, lambda _: 2, surface=side)
        reg.register(READ, lambda _: 3, surface="legacy", legacy_key="get")
        reg._entries = PointLookups(reg._entries)
        reg.unregister(READ)
        for side in ("default", "tool", "custom"):
            self.assertFalse(reg.has(READ, side))
            self.assertTrue(reg.has(WRITE, side))
        self.assertNotIn(("get", "legacy"), reg._legacy_entries)

    def test_reentrant_notification_sees_the_published_surface_and_can_unregister(self):
        reg = self.registry
        reader = reg.build_pool(plugin="reader", host=None, surface="custom", declared={READ})
        observed = []

        def changed(changes):
            observed.append(READ in reader)
            if reg.has(READ, "custom"):
                reg.unregister(READ)

        with patch.object(reg, "process_pool") as process:
            process.changed.side_effect = changed
            reg.register(READ, lambda _: 1, surface="custom")
        self.assertEqual(observed, [True, False])
        self.assertFalse(reg.has(READ, "custom"))

    def test_closed_branch_does_not_keep_retired_provider_alive(self):
        reg = self.registry

        def provider(_):
            return 1

        original = ref(provider)
        reg.register(READ, provider)
        branch = reg.build_pool(plugin="reader", host=None, surface=primary_surface(), declared={READ}).branch(READ)
        self.assertEqual(branch[READ], 1)
        branch.close()
        reg.unregister(READ)
        del provider
        gc.collect()
        self.assertIsNone(original())
        self.assertEqual(branch.status(READ), "disposed")
        with self.assertRaises(CapabilityDenied):
            branch[READ]

    def test_group_revalidates_once_per_grant_and_rejects_revocation(self):
        class CountChecks(dict):
            checks = 0

            def keys(self):
                self.checks += 1
                return super().keys()

        reg = self.registry
        policy = {READ, WRITE}
        surface = primary_surface()
        source = reg.build_pool(plugin="store", host=None, surface=surface, declared=policy)
        source.provide_many({READ: lambda x: x, WRITE: lambda x: x})
        call = reg.build_pool(plugin="reader", host=None, surface=surface, declared={READ})[READ]
        publication = source._scope.publications[READ, surface]
        publication.actions = actions = CountChecks(publication.actions)
        with patch.object(reg, "resolve_declared", side_effect=lambda name: policy):
            reg.invalidate_declared("store")
            for n in range(32):
                self.assertEqual(call(n), n)
            self.assertEqual(actions.checks, 1)
            policy.remove(WRITE)
            reg.invalidate_declared("store")
            policy.add(WRITE)
            reg.invalidate_declared("store")
            with self.assertRaises(CapabilityDenied):
                call(1)
