"""受管任务不能等待需要这些任务先退出的生命周期切换。"""

import asyncio
import unittest

from drifox_zero import Context


class AsyncReentrantUpdates(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)
        self.contexts = []
        self.fork = await self.root.plugin_async(lambda ctx, n: self.contexts.append(ctx), 1)

    async def check_reentry(self, action):
        async def work():
            try:
                async with asyncio.timeout(0.5):
                    await action()
            except RuntimeError as exc:
                return str(exc)
            except TimeoutError:
                return "timeout"
            return "accepted"

        result = await self.contexts[0].task(work, cancel=False)
        self.assertIn("自身", result)
        self.assertEqual(self.fork.status, "active")
        self.assertEqual(len(self.contexts), 1)
        self.assertEqual(await self.fork.update(3), "active")
        self.assertEqual(self.fork.config, 3)

    async def test_background_task_cannot_restart_own_generation(self):
        await self.check_reentry(lambda: self.fork.update(2))

    async def test_background_task_cannot_rebind_own_dependency(self):
        await self.check_reentry(lambda: self.fork.set_inject(["root:missing"]))

    async def test_trial_worker_cannot_wait_for_own_activation(self):
        seen = []

        async def plugin(ctx, n):
            if n == 0:
                return

            async def work():
                try:
                    async with asyncio.timeout(0.5):
                        await fork.settle()
                except RuntimeError as exc:
                    seen.append(str(exc))
                except TimeoutError:
                    seen.append("timeout")

            await ctx.task(work, cancel=False)

        fork = await self.root.plugin_async(plugin, 0)
        self.assertEqual(await fork.update(1), "active")
        self.assertTrue(seen and "自身" in seen[0], seen)

    async def test_accept_callback_cannot_schedule_its_own_restart(self):
        results = []

        async def plugin(ctx, n):
            async def accept(value):
                if value == 3:
                    return
                try:
                    await fork.update(3)
                except RuntimeError as exc:
                    results.append(str(exc))

            ctx.accept(accept)

        fork = await self.root.plugin_async(plugin, 1)
        async with asyncio.timeout(1):
            await fork.update(2)
        self.assertEqual(fork.config, 2)
        self.assertTrue(results and "自身" in results[0])

    async def test_eager_task_is_owned_before_its_first_await(self):
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        loop.set_task_factory(asyncio.eager_task_factory)
        try:
            await self.check_reentry(lambda: self.fork.update(2))
        finally:
            loop.set_task_factory(previous)
