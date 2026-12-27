"""旧实例在新版本通过试载前应持续提供服务。"""

import asyncio
import unittest

from drifox_zero import Context, UpdateSupersededError


class RestartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.closed = []
        self.signals = {}

    async def apply(self, ctx, n):
        self.signals[n] = ctx.signal
        ctx.on_dispose_async(lambda: self.closed.append(n))
        ctx.task(ctx.signal.wait, cancel=False)
        ctx.on("version", lambda: n)
        ctx.provide("read", lambda: n)
        if n == 2:
            self.entered.set()
            await self.release.wait()
            raise ValueError("bad candidate")

    async def test_old_still_callable_until_success(self):
        root = self.root
        fork = await root.plugin_async(self.apply, 1, name="source")
        read = root["source:read"]
        transitions = []
        root.inject("source:read", lambda ctx: transitions.append(ctx["source:read"]()))
        update = asyncio.create_task(fork.update(2))
        await self.entered.wait()
        during = root.get("source:read")
        observed = (during() if during else None, root.emit("version"), fork.config, self.signals[1].is_set())
        self.release.set()
        with self.assertRaisesRegex(ValueError, "bad candidate"):
            await update
        self.assertEqual(observed, (1, [1], 1, False))
        self.assertEqual((read(), root["source:read"](), fork.status, fork.config), (1, 1, "active", 1))
        self.assertEqual((transitions, self.closed, root.emit("version")), ([1], [2], [1]))
        await fork.update(3)
        self.assertEqual((transitions, self.closed, root.emit("version")), ([1, 3], [2, 1], [3]))
        with self.assertRaises(PermissionError):
            read()

    async def test_cancel_and_supersede(self):
        fork = await self.root.plugin_async(self.apply, 1, name="source")
        pending = asyncio.create_task(fork.update(2))
        await self.entered.wait()
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(self.closed, [2])
        self.assertEqual(self.root["source:read"](), 1)
        self.entered.clear()
        pending = asyncio.create_task(fork.update(2))
        await self.entered.wait()
        await fork.update(3)
        with self.assertRaises(UpdateSupersededError):
            await pending
        self.assertEqual(self.closed, [2, 2, 1])
        self.assertEqual(self.root["source:read"](), 3)

    async def test_declined_accept_and_conflict_retain_previous_instance(self):
        self.root.provide("taken", lambda: "other")

        async def service(ctx, config):
            ctx.accept(lambda _: False)
            ctx.provide("read", lambda: config["n"])
            if config["n"] == 2:
                ctx.provide("taken", lambda: "wrong")

        fork = await self.root.plugin_async(service, {"n": 1}, name="root")
        with self.assertRaises(RuntimeError):
            await fork.update({"n": 2})
        self.assertEqual((self.root["read"](), self.root["taken"]()), (1, "other"))
        self.assertEqual(fork.config, {"n": 1})
