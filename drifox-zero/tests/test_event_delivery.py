import asyncio
import unittest
import weakref
from inspect import isawaitable

from drifox_zero import Context


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)

    async def test_single_emitter_claims_once_before_reentry_and_unlocks_before_callback(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(1) as executor:

            def nested(*, value):
                return value, executor.submit(self.root.emit, "tick").result(timeout=2)

            self.root.once("tick", nested)
            self.assertEqual(self.root.emit("tick", value=7), [(7, [])])
            self.assertEqual(self.root.emit("tick"), [])

    async def test_emitter_skips_removed_sibling_and_defers_new_subscription(self):
        def replace():
            remove()
            self.root.on("tick", lambda: "new")
            return "first"

        self.root.once("tick", replace)
        remove = self.root.on("tick", lambda: self.fail("removed"))
        self.assertEqual(self.root.emit("tick"), ["first", None])
        self.assertEqual(self.root.emit("tick"), ["new"])

    async def test_completed_cascade_releases_arguments_without_cyclic_gc(self):
        class Payload:
            pass

        for event in ("empty", "handled", "stopped"):
            if event == "handled":
                self.root.on(event, lambda payload, proceed: proceed())
            elif event == "stopped":
                self.root.on(event, lambda payload, proceed: 7)
            payload = Payload()
            ref = weakref.ref(payload)
            self.assertEqual(self.root.cascade(event, payload, lambda: 7), 7)
            del payload
            self.assertIsNone(ref())

    async def test_parallel_waits_for_every_listener_and_aggregates_errors(self):
        seen = []
        gate = asyncio.Event()

        async def first(value):
            await gate.wait()
            seen.append(value)

        async def second(value):
            gate.set()
            raise ValueError("two")

        self.root.once("save", first)
        self.root.once("save", second)
        self.root.once("save", lambda _: 1 / 0)
        with self.assertRaises(ExceptionGroup) as raised:
            await asyncio.wait_for(self.root.emit_async("save", 3), 2)
        self.assertEqual([type(e) for e in raised.exception.exceptions], [ValueError, ZeroDivisionError])
        self.assertEqual(seen, [3])
        self.assertEqual(await self.root.emit_async("save", 4), [])

    async def test_bail_preserves_false_and_skips_removed_listeners(self):
        seen = []
        self.root.on("check", lambda: seen.append(1))
        self.root.once("check", lambda: False, prepend=True)
        self.assertIs(self.root.bail("check"), False)
        self.assertEqual(seen, [])

        async def remove():
            await asyncio.sleep(0)
            stop()

        self.root.on("check", remove, prepend=True)
        stop = self.root.on("check", lambda: seen.append(2))
        self.root.on("check", lambda: 0)
        self.root.on("check", lambda: seen.append(3))
        self.assertEqual(await self.root.bail_async("check"), 0)
        self.assertEqual(seen, [1])

    async def test_cascade_supports_async_onion_and_single_use_continuation(self):
        async def outer(value, proceed):
            result = await proceed()
            with self.assertRaises(RuntimeError):
                proceed()
            return value + result + value

        async def inner():
            return "end"

        self.root.once("hook", outer)
        self.root.on("hook", lambda value, proceed: proceed())
        result = self.root.cascade("hook", "*", inner)
        assert isawaitable(result)
        self.assertEqual(await result, "*end*")
        self.root.on("hook", lambda *_: "stopped", prepend=True)
        self.assertEqual(self.root.cascade("hook", "!", self.fail), "stopped")

    async def test_dispose_skips_remaining_chain_and_original_emit_still_returns_results(self):
        client = self.root.isolate("db")
        self.root.on("hook", lambda proceed: (client.dispose(), proceed())[1])
        client.on("hook", lambda _: self.fail("closed listener"))
        self.assertEqual(self.root.cascade("hook", lambda: 7), 7)
        self.root.on("plain", lambda: "old")
        self.root.once("plain", lambda: "first", prepend=True)
        self.assertEqual(self.root.emit("plain"), ["first", "old"])
        self.assertEqual(self.root.emit("plain"), ["old"])

    async def test_prepend_during_dispatch_preserves_previous_snapshot_and_order(self):
        stop = self.root.on("data", lambda **kw: self.fail("removed listener"))
        self.root.on("data", lambda value: ("end", value))

        def first(value):
            stop()
            self.root.on("data", lambda value: ("new", value), prepend=True)
            return "first", value

        self.root.on("data", lambda value: ("middle", value), prepend=True)
        self.root.once("data", first, prepend=True)
        self.assertEqual(self.root.emit("data", value=1), [("first", 1), ("middle", 1), None, ("end", 1)])
        self.assertEqual(self.root.emit("data", 2), [("new", 2), ("middle", 2), ("end", 2)])
        self.assertEqual(await self.root.emit_async("data", 3), [("new", 3), ("middle", 3), ("end", 3)])
