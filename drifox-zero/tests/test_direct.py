"""验证可撤销的直接绑定实际跨过服务发布、能力池和注入层。"""

import asyncio
import gc
import unittest
import weakref
from unittest.mock import patch

from drifox_zero import Context, direct, turns
from drifox_zero.capabilities.pool import current_service_caller
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.distribution import primary_surface


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Context(name="clock")
        self.addCleanup(self.ctx.dispose)

    def test_same_callable_but_different_generation(self):
        def empty():
            pass

        withdraw = self.ctx.provide("tick", empty)
        before = self.ctx["tick"]
        self.assertIsNone(before())
        assert withdraw is not None
        withdraw()
        self.ctx.provide("tick", empty)
        self.assertIsNone(self.ctx["tick"]())
        with self.assertRaises(PermissionError):
            before()

    def test_multiple_consumers_and_nested_disposal(self):
        root = self.ctx
        saved = []
        remove = root.provide("sum", direct(lambda x, y: x + y))
        parent = root["sum"]
        first = root.inject("sum", lambda sub: saved.append(sub["sum"]))
        root.inject("sum", lambda sub: saved.append(sub["sum"]))
        self.assertEqual(saved[0](y=4, x=5), 9)
        first()
        with self.assertRaises(PermissionError):
            saved[0](1, 2)
        self.assertEqual(parent(2, 3), 5)
        self.assertEqual(saved[1](3, 4), 7)
        assert remove is not None
        remove()
        for f in (parent, *saved):
            with self.assertRaises(PermissionError):
                f(1, 2)

    def test_caller_and_coroutine_contract(self):
        def regular():
            return current_service_caller()

        self.ctx.provide("caller", regular)
        self.assertEqual(self.ctx["caller"](), "clock")
        self.assertEqual(current_service_caller(), "")

        async def answer():
            return 42

        with self.assertRaises(TypeError):
            direct(answer)
        self.ctx.provide("deferred", lambda: answer())
        pending = self.ctx["deferred"]()
        self.ctx.dispose()
        with self.assertRaises(PermissionError):
            asyncio.run(pending)

    def test_no_retry_and_no_memoization(self):
        values = []

        def update(x):
            values.append(x)
            if x < 0:
                raise ValueError
            return len(values)

        self.ctx.provide("update", direct(update))
        fn = self.ctx["update"]
        self.assertEqual((fn(1), fn(1)), (1, 2))
        with self.assertRaises(ValueError):
            fn(-1)
        self.assertEqual(values, [1, 1, -1])

    def test_context_versions_and_group_swap(self):
        reg = CapabilityRegistry()
        self.addCleanup(reg.clear)
        cid = "service.math:read"
        pool = reg.build_pool(surface=primary_surface(), host=None, plugin="math", declared={cid})
        group = pool.provide_many({cid: lambda: 1})
        previous = pool[cid]
        version = turns.Version()
        group.replace({cid: lambda: 2})
        current = pool[cid]
        self.assertEqual(current(), 2)
        self.assertEqual(version.run(current), 1)
        with self.assertRaises(PermissionError):
            previous()
        group()
        with self.assertRaises(PermissionError):
            version.run(current)

    def test_revoke_regrant_branch_and_registry_clear(self):
        cid = "service.math:read"
        reg = CapabilityRegistry()
        self.addCleanup(reg.clear)
        surface = primary_surface()
        policy = {cid}
        with patch.object(reg, "resolve_declared", side_effect=lambda name: policy):
            pub = reg.build_pool(surface=surface, host=None, plugin="math")
            withdraw = pub.provide(cid, direct(lambda x: x * 2))
            pool = reg.build_pool(surface=surface, host=None, plugin="reader")
            first = pool[cid]
            branch = pool.branch(cid)
            other = branch[cid]
            branch.close()
            with self.assertRaises(PermissionError):
                other(1)
            self.assertEqual(first(2), 4)
            policy.remove(cid)
            reg.invalidate_declared("reader")
            policy.add(cid)
            reg.invalidate_declared("reader")
            with self.assertRaises(PermissionError):
                first(2)
            fresh = reg.build_pool(surface=surface, host=None, plugin="reader")[cid]
            self.assertEqual(fresh(3), 6)
            reg.unregister(cid, surface=surface)
            with self.assertRaises(PermissionError):
                fresh(3)
            withdraw()
            pub.provide(cid, direct(lambda x: x + 1))
            latest = reg.build_pool(surface=surface, host=None, plugin="reader")[cid]
            self.assertEqual(latest(3), 4)
            reg.clear()
            with self.assertRaises(PermissionError):
                latest(3)

    def test_retired_target_collectible_and_untouched_sibling(self):
        def install():
            def read(x):
                return x * 3

            remove = self.ctx.provide("old", direct(read))
            return weakref.ref(read), self.ctx["old"], remove

        target, fn, remove = install()
        self.ctx.provide("sibling", direct(lambda x: x + 1))
        sibling = self.ctx["sibling"]
        self.assertEqual(fn(2), 6)
        assert remove is not None
        remove()
        gc.collect()
        self.assertIsNone(target())
        self.assertEqual(sibling(1), 2)
        with self.assertRaises(PermissionError):
            fn(2)

    def test_transitive_invalidation_precedes_rebind(self):
        root = self.ctx
        saved = []

        def middle(sub):
            read = sub["read"]
            sub.provide("doubled", direct(lambda x: 2 * read(x)))

        def output(sub):
            doubled = sub["doubled"]
            sub.provide("out", direct(lambda x: doubled(x) + 1))

        root.inject("read", middle)
        root.inject("doubled", output)
        root.inject("out", lambda sub: saved.append(sub["out"]))
        stop = root.provide("read", direct(lambda x: x + 1))
        self.assertEqual(saved[0](2), 7)
        assert stop is not None
        stop()
        root.provide("read", direct(lambda x: x + 2))
        with self.assertRaises(PermissionError):
            saved[0](2)
        self.assertEqual(saved[1](2), 9)

    def test_foreign_callable_signature(self):
        class External:
            def __call__(self, x):
                return x * 2

        with self.assertRaises(ValueError):
            direct(External())
        self.ctx.provide("read", direct(External(), arity=1))
        self.assertEqual(self.ctx["read"](5), 10)
        with self.assertRaises(TypeError):
            self.ctx["read"]()
        with self.assertRaises(TypeError):
            direct(lambda *args: args)
