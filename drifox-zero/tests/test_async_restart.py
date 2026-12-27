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

    async def test_external_write_compensated_on_failure_and_cancel_only(self):
        import tempfile
        from pathlib import Path

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "version"
        log = []

        async def service(ctx, n):
            old = path.read_bytes() if path.exists() else b""

            async def restore():
                await asyncio.sleep(0)
                path.write_bytes(old)
                log.append(("restore", n))

            ctx.on_rollback(restore)
            ctx.on_rollback(lambda: log.append(("rejected", n)))
            path.write_bytes(str(n).encode())
            if n == 2:
                raise ValueError("version")
            if n == 3:
                self.entered.set()
                await self.release.wait()
            ctx.provide("read", lambda: n)

        fork = await self.root.plugin_async(service, 1)
        with self.assertRaises(ValueError):
            await fork.update(2)
        self.assertEqual(path.read_bytes(), b"1")
        task = asyncio.create_task(fork.update(3))
        await asyncio.wait_for(self.entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(path.read_bytes(), b"1")
        self.assertEqual(self.root["service:read"](), 1)
        await fork.update(4)
        await fork.dispose()
        self.assertEqual(path.read_bytes(), b"4")
        self.assertEqual(log, [("rejected", 2), ("restore", 2), ("rejected", 3), ("restore", 3)])

    async def test_rollback_only_during_trial_and_releases_captures(self):
        import gc
        import weakref

        with self.assertRaises(RuntimeError):
            self.root.on_rollback(lambda: None)

        class Resource:
            pass

        refs = []

        def service(ctx):
            resource = Resource()
            refs.append(weakref.ref(resource))
            ctx.on_rollback(lambda: refs.append(resource))
            ctx.provide("read", lambda: 1)

        fork = self.root.plugin(service)
        gc.collect()
        self.assertIsNone(refs[0]())
        fork.dispose()
        self.assertEqual(len(refs), 1)

    async def test_report_initial_and_compensation_failures_together(self):
        async def service(ctx):
            async def fail():
                raise OSError("restore")

            ctx.on_rollback(fail)
            ctx.on_rollback(lambda: self.closed.append(1))
            ctx.provide("read", lambda: 1)
            raise ValueError("load")

        with self.assertRaises(ExceptionGroup) as raised:
            await self.root.plugin_async(service)
        self.assertEqual([str(e) for e in raised.exception.exceptions], ["load", "restore"])
        self.assertEqual(self.closed, [1])
        self.assertIsNone(self.root.get("service:read"))
        self.assertFalse(self.root._async_forks)
