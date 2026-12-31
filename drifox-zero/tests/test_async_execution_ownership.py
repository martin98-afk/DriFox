"""创建任务时会执行插件代码，该代码可能同步触发卸载。"""

import asyncio
import unittest
import weakref

from drifox_zero import Context


class ExecutionOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Context()
        self.addAsyncCleanup(self.root.adispose)
        contexts = []
        self.fork = await self.root.plugin_async(contexts.append)
        self.ctx = contexts.pop()

    async def test_factory_disposal_closes_unstarted_coroutine(self):
        ran = []

        async def work():
            ran.append(True)

        def create():
            self.root.dispose()
            return work()

        with self.assertRaisesRegex(RuntimeError, "卸载"):
            self.ctx.task(create)
        await self.fork.settle()
        await asyncio.sleep(0)
        self.assertTrue(self.ctx.signal.is_set())
        self.assertFalse(ran)

    async def test_eager_disposal_cancels_task_before_it_can_resume(self):
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        events = []
        # 进入清理后仍有一轮等待，ctx 尚在，但本次卸载已检查过任务表。
        self.ctx.on_dispose_async(lambda: asyncio.sleep(0))

        async def work():
            self.root.dispose()
            try:
                await asyncio.sleep(0)
                events.append("resumed")
            finally:
                events.append("closed")

        loop.set_task_factory(asyncio.eager_task_factory)
        try:
            with self.assertRaisesRegex(RuntimeError, "卸载"):
                self.ctx.task(work)
        finally:
            loop.set_task_factory(previous)
        await self.fork.settle()
        await asyncio.sleep(0)
        self.assertEqual(events, ["closed"])

    async def test_repeat_close_keeps_released_execution_detached(self):
        run = self.ctx._execution
        released = []
        self.ctx.on_dispose_async(lambda: released.append(True))
        await self.fork.dispose()
        await run.close()
        self.assertEqual(released, [True])
        self.assertIsNone(run.ctx)
        self.assertTrue(self.ctx.signal.is_set())

    async def test_reported_cleanup_failure_does_not_keep_context_alive(self):
        def fail():
            raise ValueError("cleanup failed")

        self.ctx.on_dispose_async(fail)
        previous = weakref.ref(self.ctx)
        del self.ctx
        try:
            await self.fork.dispose()
        except ValueError as exc:
            self.assertIs(self.fork.error, exc)
        else:
            self.fail("清理失败应传给等待者")
        self.assertIsNone(previous())
