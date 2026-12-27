"""独立宿主用的可选 asyncio 循环。"""

import asyncio
import socket
import sys
import unittest
from unittest.mock import patch


class StandaloneLoopTests(unittest.TestCase):
    def test_self_wakeup_timers_and_real_io(self):
        from drifox_zero import Context, standalone_loop

        async def run():
            loop = asyncio.get_running_loop()
            root = Context()
            done = asyncio.Event()
            seen = []

            async def plugin(ctx):
                async def worker():
                    await ctx.signal.wait()
                    seen.append("stop")

                ctx.task(worker, cancel=False)

            try:
                await root.plugin_async(plugin)
                loop.call_soon_threadsafe(done.set)
                await asyncio.sleep(0)
                await asyncio.wait_for(done.wait(), 1)
                done.clear()
                await asyncio.to_thread(loop.call_soon_threadsafe, done.set)
                await asyncio.wait_for(done.wait(), 1)
                reader, writer = socket.socketpair()
                with reader, writer:
                    reader.setblocking(False)
                    writer.setblocking(False)
                    pending = asyncio.create_task(loop.sock_recv(reader, 8))
                    await asyncio.sleep(0)
                    self.assertFalse(pending.done())
                    loop.call_later(0.001, writer.send, b"test")
                    self.assertEqual(await asyncio.wait_for(pending, 2), b"test")
                await asyncio.sleep(0)
            finally:
                await root.adispose()
            self.assertEqual(seen, ["stop"])

        asyncio.run(run(), loop_factory=standalone_loop)

    @unittest.skipUnless(sys.platform == "darwin", "macOS kqueue")
    def test_select_unavailable_keeps_wakeup(self):
        from drifox_zero import standalone_loop

        async def run():
            loop = asyncio.get_running_loop()
            seen = []
            with patch("selectors.SelectSelector.select", side_effect=ValueError("fd out of range")) as probe:
                loop.call_soon_threadsafe(seen.append, "ok")
                await asyncio.sleep(0)
                self.assertEqual(seen, ["ok"])
                self.assertTrue(probe.called)

        asyncio.run(run(), loop_factory=standalone_loop)

    @unittest.skipUnless(sys.platform == "darwin", "macOS kqueue")
    def test_promote_preserves_active_readers_and_writes(self):
        import selectors
        from contextlib import ExitStack

        from drifox_zero import standalone_loop

        async def run():
            loop = asyncio.get_running_loop()
            with ExitStack() as stack:
                pairs = [socket.socketpair() for _ in range(36)]
                for pair in pairs:
                    for sock in pair:
                        stack.enter_context(sock)
                        sock.setblocking(False)
                writable = asyncio.Event()
                first = pairs[0][1]

                def on_write():
                    loop.remove_writer(first)
                    writable.set()

                loop.add_writer(first, on_write)
                tasks = [asyncio.create_task(loop.sock_recv(r, 1)) for r, _ in pairs]
                await asyncio.sleep(0)
                self.assertIsInstance(loop._selector.backend, selectors.DefaultSelector)
                await asyncio.wait_for(writable.wait(), 2)
                for i, (_, writer) in enumerate(pairs):
                    await loop.sock_sendall(writer, bytes([i]))
                received = await asyncio.wait_for(asyncio.gather(*tasks), 2)
                self.assertEqual(b"".join(received), bytes(range(len(pairs))))
                self.assertIsInstance(loop._selector.backend, selectors.DefaultSelector)

        asyncio.run(run(), loop_factory=standalone_loop)

    def test_default_runner_is_local_and_closes_loop(self):
        from drifox_zero import run

        factory = asyncio.new_event_loop
        created = []

        async def sample():
            created.append(asyncio.get_running_loop())
            await asyncio.sleep(0)
            return 42

        self.assertEqual(run(sample()), 42)
        self.assertTrue(created[-1].is_closed())
        self.assertIs(asyncio.new_event_loop, factory)
        with patch("drifox_zero.async_lifecycle.standalone_loop", side_effect=AssertionError):
            self.assertEqual(run(sample(), loop_factory=factory), 42)
            self.assertTrue(created[-1].is_closed())
            self.assertEqual(asyncio.run(sample()), 42)

    def test_existing_loop_and_task_context_remain_intact(self):
        import contextvars
        from drifox_zero import Context

        token = contextvars.ContextVar("plugin", default=False)

        async def app():
            root = Context()
            loop = asyncio.get_running_loop()
            original = getattr(loop, "_selector", None)
            calls = []

            def factory(loop, coro, **kwargs):
                calls.append(coro)
                return asyncio.Task(coro, loop=loop, **kwargs)

            async def plugin(ctx):
                token.set(True)
                await asyncio.sleep(0)
                self.assertTrue(token.get())
                self.assertIs(loop, asyncio.get_running_loop())

            loop.set_task_factory(factory)
            try:
                fork = await root.plugin_async(plugin)
                await fork.dispose()
                await root.adispose()
                self.assertFalse(token.get())
                self.assertIs(loop.get_task_factory(), factory)
                self.assertTrue(calls)
                self.assertIs(getattr(loop, "_selector", None), original)
            finally:
                loop.set_task_factory(None)

        asyncio.run(app())
