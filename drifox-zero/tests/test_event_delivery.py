import asyncio
import unittest

from drifox_zero import Context


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)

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
        self.assertEqual(await self.root.cascade("hook", "*", inner), "*end*")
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
