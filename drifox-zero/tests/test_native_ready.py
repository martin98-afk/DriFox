"""使用真正的 macOS 原生事件循环，检查短时唤醒、取消及描述符边界。"""

import asyncio
import gc
import os
import socket
import sys
import unittest
from unittest.mock import patch

from drifox_zero import Context
from drifox_zero import _darwin_ready as wake


@unittest.skipUnless(sys.platform == "darwin" and sys.implementation.name == "cpython", "macOS 原生 kqueue")
class NativeReadyTests(unittest.TestCase):
    def test_idle_task_and_timer_do_not_keep_writer_alive(self):
        async def app():
            loop = asyncio.get_running_loop()
            root = Context()
            selector = loop._selector
            before = len(selector.get_map())
            entered = asyncio.Event()
            gate = asyncio.Event()

            async def apply(ctx):
                await asyncio.sleep(0)
                entered.set()
                await gate.wait()
                ctx.provide("read", lambda: 10)

            loading = asyncio.create_task(root.plugin_async(apply))
            await entered.wait()
            self.assertIsNotNone(wake._active(loop))
            await asyncio.sleep(0.01)
            self.assertIsNone(wake._active(loop))
            self.assertEqual(len(selector.get_map()), before)
            gate.set()
            await loading
            self.assertEqual(root["apply:read"](), 10)
            await root.adispose()
            self.assertIs(selector, loop._selector)
            self.assertEqual(len(selector.get_map()), before)

        asyncio.run(app(), debug=False)

    def test_task_fairness_and_real_socket_traffic(self):
        async def app():
            root = Context()
            loop = asyncio.get_running_loop()
            before = len(loop._selector.get_map())
            received = bytearray()
            reader, writer = socket.socketpair()
            with reader, writer:
                reader.setblocking(False)
                writer.setblocking(False)

                async def drain():
                    while len(received) < 150:
                        received.extend(await loop.sock_recv(reader, 1024))

                task = asyncio.create_task(drain())

                async def apply(ctx):
                    await asyncio.sleep(0)
                    ctx.task(ctx.signal.wait, cancel=False)

                for i in range(150):
                    await loop.sock_sendall(writer, bytes([i]))
                    fork = await root.plugin_async(apply)
                    await fork.dispose()
                self.assertTrue(received)
                await asyncio.wait_for(task, 2)
                self.assertEqual(received, bytes(range(150)))
                await root.adispose()
                self.assertEqual(len(loop._selector.get_map()), before)
                self.assertIsNone(wake._active(loop))

        asyncio.run(app(), debug=False)

    def test_no_descriptors_and_registration_failure_are_safe(self):
        async def app():
            loop = asyncio.get_running_loop()
            before = set(os.listdir("/dev/fd"))
            for target in [
                patch.object(wake.os, "pipe", side_effect=OSError("busy")),
                patch.object(loop, "add_writer", side_effect=NotImplementedError),
            ]:
                with target as probe:
                    root = Context()

                    async def apply(ctx):
                        await asyncio.sleep(0)
                        ctx.provide("read", lambda: 5)

                    await root.plugin_async(apply)
                    self.assertTrue(probe.called)
                    self.assertEqual(root["apply:read"](), 5)
                    await root.adispose()
                self.assertEqual(set(os.listdir("/dev/fd")), before)

        asyncio.run(app(), debug=False)

    def test_limit_with_other_ready_tasks_and_loop_close(self):
        async def app():
            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: None)
            wake.wake_ready(loop)
            self.assertIsNotNone(wake._active(loop))
            for _ in range(wake._MAX_TURNS + 2):
                await asyncio.sleep(0)
            self.assertIsNone(wake._active(loop))

        asyncio.run(app(), debug=False)
        gc.collect()
        before = set(os.listdir("/dev/fd"))
        for _ in range(10):
            loop = asyncio.new_event_loop()
            loop.set_debug(False)
            loop.call_soon(lambda: None)
            wake.wake_ready(loop)
            loop.close()
        gc.collect()
        self.assertEqual(set(os.listdir("/dev/fd")), before)
