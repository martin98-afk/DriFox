"""目录批次在真实文件、作用域和注册表上运行。"""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from drifox_zero import PluginManager


class DirectoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = PluginManager(self.path)
        self.root = self.manager.ctx
        self.addAsyncCleanup(self.manager.aclose)

    def store(self, name, source, *deps, **manifest):
        folder = self.path / name
        info = folder / ".drifox-plugin/plugin.json"
        entry = folder / "services/__init__.py"
        info.parent.mkdir(parents=True, exist_ok=True)
        entry.parent.mkdir(exist_ok=True)
        caps = ["service." + key + ":read" for key in (name, *deps)]
        info.write_bytes(json.dumps(dict(name=name, capabilities=caps, **manifest)).encode())
        entry.write_bytes(source.encode())
        return entry

    async def test_mixed_batch_and_rollback(self):
        stops = []
        self.root.provide("read", lambda: stops)
        source = """import asyncio
async def apply(ctx, value):
    await asyncio.sleep(0)
    ctx.provide("read",lambda: value)
    log = ctx["root:read"]()
    async def stop():
        await asyncio.sleep(0)
        log.append(value)
    return stop
"""
        self.store("z", source, "root", config=1)
        mid = """import asyncio
inject = ['z:read']
async def apply(ctx):
    await asyncio.sleep(0)
    value = ctx['z:read']()
    ctx.provide('read',lambda: value+1)
"""
        self.store("b", mid, "z")
        sync = """inject=['b:read']
def apply(ctx):
    n = ctx['b:read']()
    ctx.provide('read',lambda:n*10)
"""
        self.store("a", sync, "b")
        root = await self.manager.start_async()
        self.assertEqual(root["a:read"](), 20)
        read = root["z:read"]
        seen = []
        root.inject(["a:read", "z:read"], lambda c: seen.append((c["a:read"](), c["z:read"]())))
        self.store("z", source, "root", config=2)
        self.store("b", mid + "    raise ValueError('bad')", "z")
        with self.assertRaisesRegex(ValueError, "bad"):
            await self.manager.reload_changed_async(["z", "b", "a"])
        self.assertEqual((read(), root["a:read"](), stops, seen), (1, 20, [2], [(20, 1)]))
        self.store("b", mid + "    assert value == 2", "z")
        self.store("a", sync + "    assert n == 3", "b")
        await self.manager.start_async()
        self.assertEqual((root["a:read"](), stops, seen), (30, [2, 1], [(20, 1), (30, 2)]))
        with self.assertRaises(PermissionError):
            read()
        await self.manager.aclose()
        self.assertEqual(stops, [2, 1, 2])

    async def test_pending_consumer_and_rebind(self):
        log = []
        self.root.provide("read", lambda: log)
        self.store(
            "client",
            """import asyncio
inject=["source:read"]
async def apply(ctx):
    value=ctx["source:read"]()
    log=ctx["root:read"]()
    log.append(value)
    ctx.provide("read",lambda:value)
    ctx.task(ctx.signal.wait,cancel=False)
    return lambda:log.append(-value)
""",
            "source",
            "root",
        )
        root = await self.manager.start_async()
        self.assertIsNone(root.get("client:read"))
        self.store("source", "def apply(ctx): ctx.provide('read', lambda: 1)")
        await self.manager.reload_changed_async("source")
        self.assertEqual(root["client:read"](), 1)
        await self.manager.unload_async("source")
        self.assertIsNone(root.get("client:read"))
        await self.manager.enable_async("source")
        self.assertEqual(root["client:read"](), 1)
        await self.manager.aclose()
        self.assertEqual(log, [1, -1, 1, -1])

    async def test_health_failure_and_permissions(self):
        source = """import asyncio
async def register_services(pool):
    await asyncio.sleep(0)
    pool.provide("service.plugin:read",lambda: 7)
async def __drifox_health__():
    await asyncio.sleep(0)
    return True
"""
        self.store("plugin", source)
        await self.manager.start_async()
        saved = self.root["plugin:read"]
        self.store("plugin", source.replace("return True", "return False"))
        with self.assertRaisesRegex(RuntimeError, "健康检查"):
            await self.manager.reload_async("plugin")
        self.assertEqual(saved(), 7)
        self.store("plugin", "async def apply(ctx): ctx.provide('private',lambda:1)")
        with self.assertRaises(PermissionError):
            await self.manager.reload_async("plugin")
        self.assertEqual(saved(), 7)

    async def test_disk_changes_during_await_and_cancellation(self):
        initial = "def apply(ctx): ctx.provide('read',lambda:1)"
        self.store("slow", initial)
        await self.manager.start_async()
        saved = self.root["slow:read"]
        start, gate, log = asyncio.Event(), asyncio.Event(), []
        self.root.provide("read", lambda: (start, gate, log))
        before = {name for name in sys.modules if name.startswith("_drifox_services_")}
        source = """async def apply(ctx):
    start,gate,log=ctx["root:read"]()
    ctx.on_dispose_async(lambda:log.append("closed"))
    ctx.provide("read",lambda:2)
    start.set()
    await gate.wait()
"""
        path = self.store("slow", source, "root")
        change = asyncio.create_task(self.manager.reload_async("slow"))
        await asyncio.wait_for(start.wait(), 2)
        self.assertEqual(self.root["slow:read"](), 1)
        path.write_bytes(initial.encode())
        gate.set()
        with self.assertRaises(RuntimeError):
            await change
        start.clear()
        gate.clear()
        self.store("slow", source, "root")
        change = asyncio.create_task(self.manager.reload_async("slow"))
        await asyncio.wait_for(start.wait(), 2)
        change.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await change
        self.assertEqual(saved(), 1)
        self.assertEqual(log, ["closed", "closed"])
        self.assertEqual(before, {name for name in sys.modules if name.startswith("_drifox_services_")})

    async def test_host_wake_and_revoke(self):
        self.store(
            "client",
            """inject={"required":["root:read"]}
async def apply(ctx):
    state = ctx["root:read"]()
    state.append("up")
    ctx.provide("read",lambda:len(state))
    return lambda:state.append("down")
""",
            "root",
        )
        await self.manager.start_async()
        log = []
        for n in range(2):
            remove = self.root.provide("read", lambda: log)
            await self.manager.settle()
            self.assertEqual(self.root["client:read"](), 2 * n + 1)
            remove()
            await self.manager.settle()
            self.assertIsNone(self.root.get("client:read"))
        self.assertEqual(log, ["up", "down"] * 2)

    async def test_close_cancels_pending_start(self):
        event, log = asyncio.Event(), []
        self.root.provide("read", lambda: (event, log))
        self.store(
            "client",
            """import asyncio
async def apply(ctx):
    event,log=ctx["root:read"]()
    ctx.on_dispose_async(lambda:log.append("closed"))
    event.set()
    await asyncio.Event().wait()
""",
            "root",
        )
        loading = asyncio.create_task(self.manager.start_async())
        await asyncio.wait_for(event.wait(), 2)
        with self.assertRaises(RuntimeError):
            await self.manager.unload_async("client")
        await asyncio.wait_for(self.manager.aclose(), 2)
        with self.assertRaises(asyncio.CancelledError):
            await loading
        self.assertEqual(log, ["closed"])

    async def test_targeted_upstream_upgrade_rechecks_unchanged_client(self):
        source = "async def apply(ctx, n): ctx.provide('read',lambda:n)"
        self.store("source", source, config=1)
        self.store(
            "client",
            """inject=["source:read"]
async def apply(ctx):
    n = ctx["source:read"]()
    if n == 2:
        raise ValueError("version")
    ctx.provide("read",lambda:n)
""",
            "source",
        )
        root = await self.manager.start_async()
        with self.assertRaisesRegex(RuntimeError, "异步"):
            self.manager.reload("source")
        self.store("source", source, config=2)
        with self.assertRaises(ValueError):
            await self.manager.reload_changed_async(["source"])
        self.assertEqual((root["source:read"](), root["client:read"]()), (1, 1))
        self.store("source", source, config=3)
        self.assertEqual(await self.manager.reload_changed_async(["source"]), ("source",))
        self.assertEqual((root["source:read"](), root["client:read"]()), (3, 3))

    async def test_sync_entry_async_health_and_failed_cleanup(self):
        self.store(
            "sync",
            """def apply(ctx): ctx.provide("read", lambda:4)
async def __drifox_health__(): return True
""",
        )
        self.store(
            "other",
            """async def apply(ctx):
    async def release():
        raise ValueError("cleanup")
    return release
""",
        )
        root = await self.manager.start_async()
        self.assertEqual(root["sync:read"](), 4)
        with self.assertRaises(ExceptionGroup) as raised:
            await self.manager.unload_async("other")
        self.assertIsInstance(raised.exception.exceptions[0], ValueError)
        self.assertIsNone(self.manager.get_plugin("other"))

    async def test_changed_manifest_or_added_file_aborts_trial(self):
        started, gate = asyncio.Event(), asyncio.Event()
        self.root.provide("read", lambda: (started, gate))
        self.store("sample", "def apply(ctx): ctx.provide('read',lambda:1)")
        await self.manager.start_async()
        saved = self.root["sample:read"]
        content = """async def apply(ctx):
    started,gate=ctx["root:read"]()
    started.set()
    await gate.wait()
    ctx.provide("read",lambda:2)
"""
        for edit in ("manifest", "module"):
            path = self.store("sample", content, "root")
            pending = asyncio.create_task(self.manager.reload_async("sample"))
            await asyncio.wait_for(started.wait(), 2)
            if edit == "manifest":
                self.store("sample", content)
            else:
                path.with_name("new.py").write_bytes(b"v=1")
            gate.set()
            with self.assertRaises(RuntimeError):
                await pending
            self.assertEqual(saved(), 1)
            started.clear()
            gate.clear()

    async def test_cancel_cannot_commit_even_if_entry_swallows_it(self):
        started = asyncio.Event()
        self.root.provide("read", lambda: started)
        self.store(
            "sample",
            """import asyncio
async def apply(ctx):
    ctx["root:read"]().set()
    try:
        await asyncio.Future()
    except asyncio.CancelledError:
        ctx.provide("read",lambda:99)
""",
            "root",
        )
        pending = asyncio.create_task(self.manager.start_async())
        await asyncio.wait_for(started.wait(), 2)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertIsNone(self.root.get("sample:read"))

    async def test_optional_dependency_restore_and_nested_file(self):
        self.store(
            "client",
            """from .nested.helper import fallback
inject={"optional":"source:read"}
async def apply(ctx):
    provider=ctx.get("source:read")
    value=provider() if provider is not None else fallback
    ctx.provide("read",lambda:value)
""",
            "source",
        )
        helper = self.path / "client/services/nested/helper.py"
        helper.parent.mkdir()
        helper.write_bytes(b"fallback=7")
        root = await self.manager.start_async()
        self.assertEqual(root["client:read"](), 7)
        self.store("source", "async def apply(ctx): ctx.provide('read',lambda:4)")
        await self.manager.reload_async("source")
        self.assertEqual(root["client:read"](), 4)
        await self.manager.unload_async("source")
        self.assertEqual(root["client:read"](), 7)
        helper.write_bytes(b"fallback=8")
        await self.manager.reload_changed_async(["client"])
        self.assertEqual(root["client:read"](), 8)

    async def test_failed_cleanup_belongs_to_the_rejected_revision(self):
        self.store(
            "sample",
            """async def apply(ctx):
    async def stop():
        raise ValueError("cleanup")
    ctx.on_dispose_async(stop)
    raise RuntimeError("load")
""",
        )
        with self.assertRaises(ExceptionGroup) as errors:
            await self.manager.start_async()
        self.assertEqual([str(error) for error in errors.exception.exceptions], ["load", "cleanup"])
        self.store("sample", "async def apply(ctx): ctx.provide('read',lambda:11)")
        await self.manager.start_async()
        self.assertEqual(self.root["sample:read"](), 11)

    async def test_sync_generator_inject_preserved(self):
        self.store(
            "client",
            """inject=iter(["source:read"])
def apply(ctx):
    value=ctx["source:read"]()
    ctx.provide("read",lambda:value)
""",
            "source",
        )
        root = await self.manager.start_async()
        self.assertIsNone(root.get("client:read"))
        self.store("source", "async def apply(ctx): ctx.provide('read',lambda:1)")
        await self.manager.reload_async("source")
        self.assertEqual(root["client:read"](), 1)
