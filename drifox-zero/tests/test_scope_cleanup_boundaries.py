"""通过公开上下文验证插件释放和中断边界。"""

import asyncio
import gc
import unittest
import weakref

from drifox_zero import Context


class ScopeCleanupTests(unittest.TestCase):
    def test_used_handle_releases_scope_even_if_cleanup_raises(self):
        def fail():
            raise ValueError("cleanup")

        root = Context()
        scope = weakref.ref(root._scope)
        stop = root.on_dispose(fail)
        with self.assertRaises(ValueError):
            stop()
        root.dispose()
        del root
        gc.collect()
        self.assertIsNone(scope())
        stop()

    def test_falsey_effect_cleanup_runs_once_even_on_reentrant_unload(self):
        class Cleanup(list):
            def __call__(self):
                self.append("released")

        for unload in ("stop", "dispose", "setup"):
            with self.subTest(unload=unload):
                root = Context()
                cleanup = Cleanup()

                def setup():
                    if unload == "setup":
                        root.dispose()
                    return cleanup

                stop = root.effect(setup)
                if unload == "stop":
                    stop()
                root.dispose()
                stop()
                self.assertEqual(cleanup, ["released"])

    def test_cancelled_inject_does_not_leave_an_unreachable_subscription(self):
        root = Context()
        self.addCleanup(root.dispose)
        root.provide("data", lambda: 1)
        released = []

        def setup(child):
            child.on_dispose(lambda: released.append("partial"))
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            root.inject("data", setup)
        self.assertEqual(root.snapshot()["bindings"], [])
        self.assertEqual(released, ["partial"])
        root.dispose()
        self.assertEqual(released, ["partial"])

    def test_interrupted_rebind_can_retry(self):
        root = Context()
        self.addCleanup(root.dispose)
        attempts = []

        def setup(child):
            attempts.append(child["data"]())
            if len(attempts) == 1:
                raise asyncio.CancelledError

        handle = root.inject("data", setup)
        with self.assertRaises(asyncio.CancelledError):
            root.provide("data", lambda: 1)
        self.assertEqual(handle.snapshot()["status"], "failed")
        self.assertTrue(handle.retry())
        self.assertEqual(attempts, [1, 1])
        self.assertEqual(handle.snapshot()["status"], "active")
