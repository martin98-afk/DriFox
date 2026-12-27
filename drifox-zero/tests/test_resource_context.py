"""标准库资源管理器和插件的生命周期一致。"""

import asyncio
import unittest
from contextlib import asynccontextmanager, contextmanager
from io import BytesIO

from drifox_zero import Context


class ResourceTests(unittest.IsolatedAsyncioTestCase):
    def test_enter_context_rollback_and_unload(self):
        root = Context()
        self.addCleanup(root.dispose)
        handles = []

        def plugin(ctx, version):
            stream = ctx.enter_context(BytesIO(version))
            handles.append(stream)
            ctx.provide("data", stream.getvalue)
            if version == b"bad":
                raise ValueError("unavailable")

        good = root.plugin(plugin, b"good", name="files")
        with self.assertRaises(ValueError):
            root.plugin(plugin, b"bad", name="other")
        self.assertTrue(handles[1].closed)
        self.assertEqual(root["files:data"](), b"good")
        good.dispose()
        self.assertTrue(handles[0].closed)

    def test_dispose_inside_enter(self):
        root = Context()
        events = []

        @contextmanager
        def resource():
            root.dispose()
            try:
                yield
            finally:
                events.append("exit")

        with self.assertRaises(RuntimeError):
            root.enter_context(resource())
        self.assertEqual(events, ["exit"])

    async def test_cancelled_candidate_closes_in_reverse_order(self):
        root = Context()
        self.addAsyncCleanup(root.adispose)
        ready = asyncio.Event()
        events = []

        @asynccontextmanager
        async def open_session(version):
            try:
                yield version
            finally:
                await asyncio.sleep(0)
                events.append(version)

        async def plugin(ctx, version):
            number = await ctx.enter_async_context(open_session(version))
            ctx.enter_context(self.resource(events, -version))
            ctx.provide("data", lambda: number)
            if version == 2:
                ready.set()
                await asyncio.Event().wait()

        fork = await root.plugin_async(plugin, 1, name="source")
        task = asyncio.create_task(fork.update(2))
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(events, [-2, 2])
        self.assertEqual(root["source:data"](), 1)
        await fork.dispose()
        self.assertEqual(events, [-2, 2, -1, 1])

    @staticmethod
    @contextmanager
    def resource(events, item):
        try:
            yield
        finally:
            events.append(item)
