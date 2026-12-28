import asyncio
import unittest

from drifox_zero import Context


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)

    async def test_release_waiters_and_disposal_share_one_cleanup(self):
        started, finish = asyncio.Event(), asyncio.Event()
        actions = []
        handles = []

        async def plugin(ctx):
            async def close():
                started.set()
                await finish.wait()
                actions.append("released")

            ctx.on_dispose_async(lambda: actions.append("base"))
            handles.append(ctx.on_dispose_async(close))

        fork = await self.root.plugin_async(plugin)
        release = handles.pop()
        first = asyncio.create_task(release())
        await started.wait()
        second = asyncio.create_task(release())
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        closing = asyncio.create_task(fork.dispose())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        try:
            self.assertFalse(second.done())
            self.assertFalse(closing.done())
            self.assertEqual(actions, [])
        finally:
            finish.set()
            await asyncio.gather(second, closing)
        await release()
        self.assertEqual(actions, ["released", "base"])

    async def test_effect_finishing_after_unload_is_compensated(self):
        started, finish = asyncio.Event(), asyncio.Event()
        contexts, cleaned = [], []

        async def setup():
            started.set()
            await finish.wait()
            return lambda: cleaned.append(1)

        fork = await self.root.plugin_async(lambda ctx: contexts.append(ctx), name="late")
        ctx = contexts.pop()
        pending = asyncio.create_task(ctx.effect_async(setup))
        await started.wait()
        await fork.dispose()
        finish.set()
        with self.assertRaises(RuntimeError):
            await pending
        with self.assertRaises(RuntimeError):
            await ctx.effect_async(setup)
        self.assertEqual(cleaned, [1])

    async def test_cancel_before_cleanup(self):
        events = []

        async def plugin(ctx):
            async def setup():
                async def cleanup():
                    await asyncio.sleep(0)
                    events.append("effect")

                await asyncio.sleep(0)
                return cleanup

            async def work():
                try:
                    await ctx.signal.wait()
                    events.append("abort")
                finally:
                    events.append("done")

            await ctx.effect_async(setup)
            ctx.task(work)
            ctx.provide("read", lambda: 3)
            return lambda: events.append("stop")

        fork = await self.root.plugin_async(plugin, name="source")
        read = self.root["source:read"]
        self.assertEqual(read(), 3)
        await asyncio.gather(fork.dispose(), fork.dispose())
        self.assertEqual(events, ["abort", "done", "stop", "effect"])
        with self.assertRaises(PermissionError):
            read()

    async def test_lost_dependency_cancels_load_then_rebinds(self):
        started = asyncio.Event()
        stops = []

        async def plugin(ctx):
            value = ctx["root:source"]()
            ctx.on_dispose_async(lambda: stops.append(value))
            ctx.provide("read", lambda: value)
            if value == 1:
                started.set()
                await asyncio.Future()

        fork = await self.root.plugin_async(plugin, inject="root:source", name="consumer")
        self.assertEqual(fork.status, "waiting")
        remove = self.root.provide("source", lambda: 1)
        await started.wait()
        self.assertIsNone(self.root.get("consumer:read"))
        assert remove is not None
        remove()
        self.root.provide("source", lambda: 2)
        await fork.settle()
        self.assertEqual(self.root["consumer:read"](), 2)
        await self.root.adispose()
        self.assertEqual(stops, [1, 2])

    async def test_failed_registration_rolls_back(self):
        events = []

        async def plugin(ctx):
            ctx.provide("read", lambda: 1)
            ctx.on_dispose_async(lambda: events.append("closed"))
            await asyncio.sleep(0)
            raise ValueError("boom")

        with self.assertRaisesRegex(ValueError, "boom"):
            await self.root.plugin_async(plugin, name="client")
        self.assertIsNone(self.root.get("client:read"))
        self.assertEqual(events, ["closed"])
        self.assertFalse(self.root._async_forks)

    async def test_task_drain_and_dependents_first(self):
        order = []

        async def source(ctx):
            ctx.provide("read", lambda: 1)
            return lambda: order.append("source")

        async def client(ctx):
            async def work():
                await ctx.signal.wait()
                for _ in range(4):
                    await asyncio.sleep(0)
                order.append("work")

            ctx.task(work, cancel=False)
            return lambda: order.append("client")

        provider = await self.root.plugin_async(source)
        consumer = await self.root.plugin_async(client, inject="source:read")
        await provider.dispose()
        self.assertEqual(order, ["work", "client", "source"])
        self.assertEqual(await consumer.settle(), "waiting")

    async def test_async_validation_and_supersession(self):
        from drifox_zero import UpdateSupersededError

        starts = []
        entered = asyncio.Event()
        gate = asyncio.Event()

        async def validate(config):
            if config == 1:
                entered.set()
                await gate.wait()
            if config < 0:
                raise ValueError("invalid")
            return config

        async def apply(ctx, cfg):
            starts.append(cfg)

        fork = await self.root.plugin_async(apply, 0, validate=validate)
        old = asyncio.create_task(fork.update(1))
        await entered.wait()
        await fork.update(2)
        with self.assertRaises(UpdateSupersededError):
            await old
        with self.assertRaises(ValueError):
            await fork.update(-1)
        self.assertEqual((starts, fork.config), ([0, 2], 2))
        entered.clear()
        pending = asyncio.create_task(fork.update(1))
        await entered.wait()
        await fork.dispose()
        with self.assertRaises(RuntimeError):
            await pending
        self.assertEqual(starts, [0, 2])

    async def test_later_invalid_update_keeps_previous_valid_result(self):
        events = []
        first, second = asyncio.Event(), asyncio.Event()

        async def validate(n):
            if n == 1:
                await first.wait()
            if n == 2:
                await second.wait()
                raise ValueError
            return n

        fork = await self.root.plugin_async(lambda ctx, cfg: events.append(cfg), 0, validate=validate)
        old = asyncio.create_task(fork.update(1))
        new = asyncio.create_task(fork.update(2))
        await asyncio.sleep(0)
        first.set()
        await asyncio.sleep(0)
        self.assertEqual(events, [0])
        second.set()
        with self.assertRaises(ValueError):
            await new
        await old
        self.assertEqual(events, [0, 1])

    async def test_async_dependency_change_and_task_cancel(self):
        events = []

        async def watch(ctx):
            async def waiting():
                try:
                    await asyncio.Future()
                finally:
                    events.append("cancelled")

            events.append("started")
            ctx.task(waiting)
            await asyncio.sleep(0)
            return lambda: events.append("released")

        self.root.provide("a", lambda: 1)
        fork = await self.root.plugin_async(watch, inject="root:a")
        self.assertEqual(await fork.set_inject(["root:a", "root:missing"]), "waiting")
        self.assertEqual(fork.snapshot()["missing"], ["service.root:missing"])
        self.assertEqual(events, ["started", "cancelled", "released"])
        self.assertEqual(await fork.set_inject([]), "active")
        self.assertEqual(fork.snapshot()["tasks"], 1)
        await fork.dispose()
        self.assertEqual(events, ["started", "cancelled", "released"] * 2)

    async def test_cancelled_mount_does_not_publish_or_leak(self):
        started = asyncio.Event()
        stops = []

        async def slow(ctx):
            ctx.on_dispose_async(lambda: stops.append("stop"))
            ctx.provide("read", lambda: 1)
            started.set()
            await asyncio.Future()

        pending = asyncio.create_task(self.root.plugin_async(slow))
        await started.wait()
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(stops, ["stop"])
        self.assertIsNone(self.root.get("slow:read"))
        self.assertFalse(self.root._async_forks)

    async def test_updates_release_all_generations(self):
        import gc
        import weakref

        refs = weakref.WeakSet()

        async def serve(ctx, value):
            refs.add(ctx)
            ctx.provide("read", lambda: value)
            ctx.task(ctx.signal.wait)

        fork = await self.root.plugin_async(serve, 0)
        for value in range(1, 1001):
            await fork.update(value)
            self.assertEqual(self.root["serve:read"](), value)
        await self.root.adispose()
        await asyncio.sleep(0)
        gc.collect()
        self.assertFalse(refs)
        self.assertEqual(self.root.snapshot(), {"services": [], "bindings": [], "async_forks": []})

    async def test_waits_for_nested_isolated_tasks(self):
        events = []

        async def serve(ctx):
            async def close():
                await asyncio.sleep(0)
                events.append("closed")

            return close

        child = self.root.isolate("db").isolate()
        await child.plugin_async(serve)
        await self.root.adispose()
        self.assertEqual(events, ["closed"])

    async def test_cancelled_waiter_does_not_cancel_unload(self):
        started, allow = asyncio.Event(), asyncio.Event()

        async def plugin(ctx):
            async def close():
                started.set()
                await allow.wait()

            return close

        fork = await self.root.plugin_async(plugin)
        unload = asyncio.create_task(fork.dispose())
        await started.wait()
        unload.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await unload
        allow.set()
        self.assertEqual(await fork.settle(), "disposed")

    async def test_cancelled_cleanup_still_detaches_and_releases_other_resources(self):
        events = []

        async def plugin(ctx):
            async def close():
                raise asyncio.CancelledError

            ctx.on_dispose_async(lambda: events.append("released"))
            return close

        fork = await self.root.plugin_async(plugin)
        with self.assertRaises(RuntimeError):
            await fork.dispose()
        self.assertEqual(fork.status, "disposed")
        self.assertEqual(events, ["released"])
        self.assertFalse(self.root._async_forks)

    async def test_accept_async_in_place_and_restart_on_unhandled_keys(self):
        starts = []

        async def service(ctx, cfg):
            starts.append(cfg["n"])
            value = cfg["n"]

            async def accept(new):
                nonlocal value
                await asyncio.sleep(0)
                if new["n"] < 0:
                    raise ValueError("invalid")
                value = new["n"]

            ctx.accept(accept, keys=["n"])
            ctx.provide("read", lambda: value)

        fork = await self.root.plugin_async(service, {"n": 1})
        saved = self.root["service:read"]
        await fork.update({"n": 2})
        self.assertEqual((starts, saved()), ([1], 2))
        with self.assertRaises(ValueError):
            await fork.update({"n": -1})
        self.assertEqual((fork.status, fork.config, saved()), ("active", {"n": 2}, 2))
        await fork.update({"n": 3, "restart": True})
        self.assertEqual((starts, self.root["service:read"]()), ([1, 3], 3))
        with self.assertRaises(PermissionError):
            saved()

    async def test_interrupt_in_place_change_on_dependency_loss(self):
        started = asyncio.Event()
        stops = []

        async def plugin(ctx, config):
            async def change(new):
                started.set()
                await asyncio.Future()

            ctx.accept(change)
            return lambda: stops.append(config)

        remove = self.root.provide("source", lambda: 1)
        fork = await self.root.plugin_async(plugin, 1, inject="root:source")
        task = asyncio.create_task(fork.update(2))
        await asyncio.wait_for(started.wait(), 1)
        assert remove is not None
        remove()
        self.assertEqual(await asyncio.wait_for(task, 1), "waiting")
        self.root.provide("source", lambda: 2)
        self.assertEqual(await fork.settle(), "active")
        await fork.dispose()
        self.assertEqual(stops, [1, 2])
