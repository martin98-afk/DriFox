"""保留旧会话可调用的入口，最后一个引用消失后回收分派及实现。"""

import asyncio
import gc
import unittest
from weakref import ref

from drifox_zero import turns
from drifox_zero.loaders._versions import preserve
from drifox_zero.loaders.live_source import ReloadTransaction


class CallbackLifetimeTests(unittest.TestCase):
    def publish(self, source):
        namespace = {"value": 1}
        exec(source, namespace)
        old = turns.Version()
        callback = namespace["read"]
        with ReloadTransaction() as undo:
            implementation = ref(preserve(callback, undo, namespace.copy()))
            undo.commit()
        namespace["value"] = 2
        del namespace["read"]
        return namespace, old, callback, implementation

    def test_removed_function_lives_only_until_last_callback_or_session_releases_it(self):
        namespace, old, callback, implementation = self.publish("def read(): return value")
        self.assertEqual((callback(), old.run(callback)), (2, 1))
        del callback
        gc.collect()
        self.assertIsNotNone(implementation())
        del old
        gc.collect()
        self.assertIsNone(implementation())
        self.assertFalse(any(key.startswith("_drifox_call_") for key in namespace))

    def test_rollback_removes_dispatch_even_when_trial_implementation_is_still_held(self):
        old = turns.Version()
        namespace = {"value": 1}
        exec("def read(): return value", namespace)
        callback = namespace["read"]
        with ReloadTransaction() as undo:
            trial = preserve(callback, undo, namespace.copy())
        self.assertEqual((callback(), old.run(callback), trial()), (1, 1, 1))
        self.assertFalse(hasattr(callback, "__drifox_dispatch__"))
        self.assertFalse(any(key.startswith("_drifox_call_") for key in namespace))

    def test_retired_dispatch_reports_expired_target(self):
        namespace, old, callback, implementation = self.publish("def read(): return value")
        (key,) = callback.__code__.co_names
        route = namespace[key]
        del old, callback
        gc.collect()
        self.assertIsNone(implementation())
        with self.assertRaises(ReferenceError):
            route()

    def test_cleanup_respects_rebound_globals(self):
        namespace, old, callback, implementation = self.publish("def read(): return value")
        (key,) = callback.__code__.co_names
        namespace[key] = replacement = object()
        del old, callback
        gc.collect()
        self.assertIsNone(implementation())
        self.assertIs(namespace[key], replacement)

    def test_late_iteration_and_await_keep_their_implementation(self):
        for source in ("def read(): yield value", "async def read(): return value"):
            with self.subTest(source=source):
                namespace, old, callback, implementation = self.publish(source)
                waiting = callback()
                del old, callback
                gc.collect()
                result = asyncio.run(waiting) if source.startswith("async") else next(waiting)
                self.assertEqual(result, 2)
                del waiting
                gc.collect()
                self.assertIsNone(implementation())
                self.assertFalse(any(key.startswith("_drifox_call_") for key in namespace))
