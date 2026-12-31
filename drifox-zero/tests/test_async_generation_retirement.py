"""插件更新完成后，退役上下文和已被取代的请求应立即释放。"""

import asyncio
import gc
import unittest
import weakref

from drifox_zero import Context, UpdateSupersededError


class GenerationRetirementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)

    async def test_empty_activations_do_not_wait_for_cyclic_gc(self):
        refs = weakref.WeakSet()
        signals = []

        def plugin(ctx, generation):
            refs.add(ctx)
            signals.append(ctx.signal)

        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        fork = await self.root.plugin_async(plugin, 0)
        for generation in range(1, 21):
            await fork.update(generation)
        self.assertEqual(len(refs), 1)
        await fork.dispose()
        self.assertTrue(all(signal.is_set() for signal in signals))
        self.assertFalse(refs)

    async def test_superseded_request_does_not_wait_for_unrelated_validation(self):
        first, cancelled, third = asyncio.Event(), asyncio.Event(), asyncio.Event()
        resume, finish = asyncio.Event(), asyncio.Event()

        async def validate(value):
            if value == 1:
                first.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    await resume.wait()
                    raise
            if value == 3:
                third.set()
                await finish.wait()
            return value

        starts = []
        fork = await self.root.plugin_async(lambda ctx, value: starts.append(value), 0, validate=validate)
        old = asyncio.create_task(fork.update(1))
        await first.wait()
        await fork.update(2)
        await cancelled.wait()
        pending = asyncio.create_task(fork.update(3))
        await third.wait()
        resume.set()
        try:
            with self.assertRaises(UpdateSupersededError):
                await asyncio.wait_for(old, 1)
            self.assertEqual(starts, [0, 2])
        finally:
            finish.set()
            await pending
        self.assertEqual(starts, [0, 2, 3])

    async def test_decided_requests_skip_a_cancelled_validator_still_cleaning_up(self):
        started, validated, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def validate(value):
            if value == 1:
                await started.wait()
                validated.set()
            if value == 2:
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    await finish.wait()
            return value

        fork = await self.root.plugin_async(lambda ctx, value: None, 0, validate=validate)
        first = asyncio.create_task(fork.update(1))
        second = asyncio.create_task(fork.update(2))
        await validated.wait()
        await asyncio.sleep(0)
        try:
            await fork.update(3)
            with self.assertRaises(UpdateSupersededError):
                await asyncio.wait_for(first, 1)
        finally:
            finish.set()
            with self.assertRaises(UpdateSupersededError):
                await second
        self.assertEqual(fork.config, 3)

    async def test_falsey_callable_also_validates_updates(self):
        class Validator:
            def __bool__(self):
                return False

            def __call__(self, value):
                return value * 2

        fork = await self.root.plugin_async(lambda ctx, value: None, 1, validate=Validator())
        self.assertEqual(fork.config, 2)
        await fork.update(3)
        self.assertEqual(fork.config, 6)

    async def test_eager_validator_can_start_a_newer_request(self):
        starts, pending = [], []
        finish = asyncio.Event()

        async def validate(value):
            if value == 1:
                pending.append(asyncio.create_task(fork.update(2)))
            if value == 2:
                await finish.wait()
            return value

        fork = await self.root.plugin_async(lambda ctx, value: starts.append(value), 0, validate=validate)
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        loop.set_task_factory(asyncio.eager_task_factory)
        try:
            old = asyncio.create_task(fork.update(1))
            self.assertEqual(starts, [0])
            finish.set()
            with self.assertRaises(UpdateSupersededError):
                await old
            await pending[0]
            self.assertEqual(starts, [0, 2])
        finally:
            loop.set_task_factory(previous)

    async def test_retiring_task_cannot_unload_its_successor_or_parent(self):
        rejected = []

        def plugin(ctx, generation):
            ctx.provide("read", lambda: generation)
            if generation:
                return

            async def work():
                await ctx.signal.wait()
                for action in (fork.dispose, self.root.adispose, fork.settle):
                    with self.assertRaisesRegex(RuntimeError, "自身"):
                        async with asyncio.timeout(1):
                            await action()
                    rejected.append(action.__name__)

            ctx.task(work, cancel=False)

        fork = await self.root.plugin_async(plugin, 0)
        self.assertEqual(await fork.update(1), "active")
        self.assertEqual(rejected, ["dispose", "adispose", "settle"])
        self.assertEqual(self.root["plugin:read"](), 1)

    async def test_trial_task_cannot_unload_its_own_fork(self):
        rejected = []

        async def plugin(ctx, generation):
            if not generation:
                return

            async def work():
                with self.assertRaisesRegex(RuntimeError, "自身"):
                    async with asyncio.timeout(1):
                        await fork.dispose()
                rejected.append(generation)

            await ctx.task(work, cancel=False)

        fork = await self.root.plugin_async(plugin, 0)
        self.assertEqual(await fork.update(1), "active")
        self.assertEqual(rejected, [1])

    async def test_later_acceptance_does_not_cancel_validator_cleanup_again(self):
        started, cleaning, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        released = []

        async def validate(value):
            if value == 1:
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaning.set()
                    await finish.wait()
                    released.append(value)
            return value

        fork = await self.root.plugin_async(lambda ctx, value: None, 0, validate=validate)
        first = asyncio.create_task(fork.update(1))
        await started.wait()
        await fork.update(2)
        await cleaning.wait()
        await fork.update(3)
        finish.set()
        with self.assertRaises(UpdateSupersededError):
            await first
        self.assertEqual(released, [1])

    async def test_synchronous_nested_acceptance_interrupts_eager_validation(self):
        async def validate(value):
            if value == 1:
                await fork.update(2)
                await asyncio.Future()
            return value

        fork = await self.root.plugin_async(lambda ctx, value: None, 0, validate=validate)
        loop = asyncio.get_running_loop()
        self.addCleanup(loop.set_task_factory, loop.get_task_factory())
        loop.set_task_factory(asyncio.eager_task_factory)
        first = asyncio.create_task(fork.update(1))
        try:
            done, _ = await asyncio.wait([first], timeout=1)
            self.assertIn(first, done)
            with self.assertRaises(UpdateSupersededError):
                await first
            self.assertEqual(fork.config, 2)
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)

    async def test_cancelled_release_waiter_does_not_hide_cleanup_failure_during_unload(self):
        started, allow, failed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        actions = []

        async def plugin(ctx):
            async def fail():
                started.set()
                await allow.wait()
                actions.append("failed")
                failed.set()
                raise ValueError("close failed")

            ctx.on_dispose_async(lambda: actions.append("base"))
            release = ctx.on_dispose_async(fail)

            async def close():
                waiter = asyncio.create_task(release())
                await started.wait()
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter
                allow.set()
                await failed.wait()

            return close

        fork = await self.root.plugin_async(plugin)
        with self.assertRaisesRegex(ValueError, "close failed"):
            await fork.dispose()
        self.assertEqual(actions, ["failed", "base"])
