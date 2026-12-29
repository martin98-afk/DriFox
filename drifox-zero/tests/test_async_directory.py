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

    async def test_service_project_loads_transitive_services_and_awaits_the_current_operation(self):
        from drifox_zero import ServiceProject

        def consumer(name, upstream):
            self.store(
                name,
                f"""inject = ["{upstream}:read"]
async def apply(ctx):
    read = ctx["{upstream}:read"]
    async def twice():
        return 2 * await read()
    ctx.provide("read", twice)
""",
                upstream,
                dependencies={"plugins": {upstream: "*"}},
            )

        def publish(value):
            self.store("source", f"async def read(): return {value}\ndef apply(ctx): ctx.provide('read', read)")

        publish(3)
        consumer("middle", "source")
        consumer("target", "middle")
        self.store("ignored", "raise AssertionError()")
        async with ServiceProject(self.path / "target") as project:
            self.assertEqual(project.changed, ("source", "middle", "target"))
            self.assertEqual(await project.call("read"), 12)
            publish(4)
            self.assertEqual(await project.reload(), ("source",))
            self.assertEqual(await project.call("read"), 16)
        self.assertTrue(project.manager.ctx.closed)

    async def test_revocation_before_delivery_discards_result_even_after_regrant(self):
        from unittest.mock import patch

        registry = self.root.registry
        for wrapped in (False, True):
            entered, resume = asyncio.Event(), asyncio.Event()
            calls = []

            async def read():
                calls.append(1)
                entered.set()
                await resume.wait()
                return 42

            name = "wrapped" if wrapped else "direct"
            self.root.provide(name, (lambda: read()) if wrapped else read)
            cid = f"service.{self.root.name}:{name}"
            policy = {cid}
            with patch.object(registry, "resolve_declared", lambda _: policy):

                def consumer():
                    return registry.build_pool(plugin="consumer", host=None, surface=self.root.surface, declared={cid})

                task = asyncio.create_task(consumer()[cid]())
                await asyncio.wait_for(entered.wait(), 2)
                policy.clear()
                registry.invalidate_declared("consumer")
                policy.add(cid)
                registry.invalidate_declared("consumer")
                resume.set()
                with self.assertRaises(PermissionError):
                    await task
                self.assertEqual(calls, [1])
                self.assertEqual(await consumer()[cid](), 42)

    async def test_process_health_is_part_of_async_commit_and_shutdown(self):
        from drifox_zero.loaders.process_service import ServiceError

        source = 'def register_services(pool): pool.provide("service.worker:read", lambda: 1)'
        entry = self.store("worker", source, service_process={"actions": ["read"]})
        await self.manager.start_async()
        scope = self.root.registry._service_scopes["worker"]
        worker = getattr(scope, "worker")
        self.assertTrue(worker.snapshot()["ready"])
        read = self.root["worker:read"]
        first = worker._current.process
        previous = self.manager.get_plugin("worker")
        entry.write_bytes((source + "\ndef __drifox_health__(): return False").encode())
        with self.assertRaises(ServiceError):
            await self.manager.reload_async("worker")
        self.assertIs(self.manager.get_plugin("worker"), previous)
        self.assertEqual(await read(), 1)
        entry.write_bytes(source.replace("lambda: 1", "lambda: 3").encode())
        await self.manager.reload_async("worker")
        self.assertEqual(await read(), 3)
        latest = worker._current.process
        await self.manager.unload_async("worker")
        self.assertFalse(first.is_alive())
        self.assertFalse(latest.is_alive())

    async def test_trial_consumer_can_await_candidate_process_before_commit(self):
        source = 'def register_services(pool): pool.provide("service.worker:read", lambda: 7)'
        self.store("worker", source, service_process={"actions": ["read"], "lazy": True})
        self.store(
            "client",
            """inject = ["worker:read"]
async def apply(ctx):
    result = await ctx["worker:read"]()
    ctx.provide("read", lambda: result)
""",
            "worker",
        )
        await self.manager.start_async()
        self.assertEqual(self.root["client:read"](), 7)

    async def test_cancelled_process_reload_cannot_publish_after_return(self):
        import threading
        from unittest.mock import patch

        source = 'def register_services(pool): pool.provide("service.worker:read", lambda: 1)'
        entry = self.store("worker", source, service_process={"actions": ["read"]})
        await self.manager.start_async()
        scope = self.root.registry._service_scopes["worker"]
        worker = getattr(scope, "worker")
        read = self.root["worker:read"]
        entry.write_bytes(source.replace("lambda: 1", "lambda: 2").encode())
        started, resume = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        start = worker._start_worker

        def slow():
            loop.call_soon_threadsafe(started.set)
            assert resume.wait(3)
            return start()

        with patch.object(worker, "_start_worker", slow):
            pending = asyncio.create_task(self.manager.reload_async("worker"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertEqual(await read(), 1)
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            finally:
                resume.set()
            self.assertTrue(await asyncio.to_thread(worker._settled.wait, 4))
        self.assertEqual(await read(), 1)
        await self.manager.reload_async("worker")
        self.assertEqual(await read(), 2)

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
            assert remove is not None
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

    async def test_flat_reload_uses_checked_bytes_and_rechecks_after_await(self):
        import os
        from unittest.mock import patch
        from drifox_zero.loaders import _service_code, _single_entry
        from drifox_zero.loaders._source_file import read_source

        self.store("sample", "def apply(ctx): ctx.provide('read',lambda:1)")
        await self.manager.start_async()
        saved = self.root["sample:read"]
        entered, gate = asyncio.Event(), asyncio.Event()
        self.root.provide("read", lambda: (entered, gate))
        source = """async def apply(ctx):
    entered,gate=ctx["root:read"]()
    entered.set()
    await gate.wait()
    ctx.provide("read",lambda:2)
"""
        entry = self.store("sample", source, "root")
        before = entry.stat()
        with (
            patch.object(_single_entry, "read_source", wraps=read_source) as read,
            patch.object(_service_code, "checked_code", wraps=_service_code.checked_code) as checked,
        ):
            change = asyncio.create_task(self.manager.reload_async("sample"))
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual(checked.call_count, 1)
            self.assertEqual(checked.call_args.args[1], source)
            self.assertEqual(self.root["sample:read"](), 1)
            entry.write_bytes(source.replace("lambda:2", "lambda:3").encode())
            os.utime(entry, ns=(before.st_atime_ns, before.st_mtime_ns))
            gate.set()
            with self.assertRaises(RuntimeError):
                await change
            self.assertEqual(
                [call.args[0].name for call in read.call_args_list],
                ["plugin.json", "__init__.py", "plugin.json", "__init__.py"],
            )
        self.assertEqual(saved(), 1)
        await self.manager.reload_changed_async(["sample"])
        self.assertEqual(self.root["sample:read"](), 3)

    async def test_flat_children_read_twice_and_unused_changes_abort_publication(self):
        import os
        from collections import Counter
        from unittest.mock import patch
        from drifox_zero.loaders import _single_entry, service_loader
        from drifox_zero.loaders._source_file import read_source

        entry = self.store("sample", "from .helper import value\ndef apply(ctx): ctx.provide('read',lambda:value)")
        helper = entry.with_name("helper.py")
        unused = entry.with_name("Unused.py")
        helper.write_bytes(b"value = 1")
        unused.write_bytes(b"value = 3")
        with (
            patch.object(_single_entry, "read_source", wraps=read_source) as read,
            patch.object(service_loader, "read_source", wraps=read_source) as extra,
        ):
            await self.manager.start_async()
            self.assertEqual(
                Counter(call.args[0].name for call in read.call_args_list),
                {"plugin.json": 2, "__init__.py": 2, "helper.py": 2, "Unused.py": 2},
            )
            extra.assert_not_called()
        self.assertIsNone(vars(self.root.registry._service_scopes["sample"])["_service_children"])
        full, flat = self.manager._read("sample"), self.manager._read("sample", capture={})
        assert full is not None and flat is not None
        self.assertEqual(full.revision, flat.revision)
        saved = self.root["sample:read"]
        self.assertEqual(saved(), 1)
        entered, gate = asyncio.Event(), asyncio.Event()
        self.root.provide("read", lambda: (entered, gate))
        self.store(
            "sample",
            """from .helper import value
async def apply(ctx):
    entered, gate = ctx['root:read']()
    entered.set()
    await gate.wait()
    ctx.provide('read', lambda: value)
""",
            "root",
        )
        helper.write_bytes(b"value = 2")
        change = asyncio.create_task(self.manager.reload_async("sample"))
        await asyncio.wait_for(entered.wait(), 2)
        stamp = unused.stat()
        unused.write_bytes(b"value = 4")
        os.utime(unused, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        gate.set()
        with self.assertRaises(RuntimeError):
            await change
        self.assertEqual(saved(), 1)
        await self.manager.reload_async("sample")
        self.assertEqual(self.root["sample:read"](), 2)

    async def test_link_substitution_with_identical_source_rejects_candidate(self):
        self.store("sample", "def apply(ctx): ctx.provide('read',lambda:1)")
        root = await self.manager.start_async()
        entered, gate = asyncio.Event(), asyncio.Event()
        root.provide("read", lambda: (entered, gate))
        entry = self.store(
            "sample",
            """async def apply(ctx):
    entered,gate=ctx["root:read"]()
    entered.set()
    await gate.wait()
    ctx.provide("read",lambda:2)
""",
            "root",
        )
        change = asyncio.create_task(self.manager.reload_async("sample"))
        await asyncio.wait_for(entered.wait(), 2)
        archived = self.path / "moved"
        entry.parent.rename(archived)
        try:
            entry.parent.symlink_to(archived, target_is_directory=True)
        except OSError:
            change.cancel()
            await asyncio.gather(change, return_exceptions=True)
            self.skipTest("directory symlinks unavailable")
        gate.set()
        with self.assertRaises((OSError, ValueError, RuntimeError)):
            await change
        self.assertEqual(root["sample:read"](), 1)

    async def test_flat_assets_keep_full_revision_and_reject_nested_source_during_registration(self):
        from drifox_zero.loaders._single_entry import FlatSnapshot

        entry = self.store("sample", "def apply(ctx): ctx.provide('read',lambda:1)")
        folder = entry.parent.resolve()
        cache = folder / "__pycache__"
        cache.mkdir()
        (cache / "helper.cpython-314.pyc").write_bytes(b"ignored")
        (folder / "settings.json").write_bytes(b"{}")
        snapshot = FlatSnapshot.capture(folder.parent, 100000)
        assert snapshot is not None
        self.assertIsNone(snapshot.children)
        await self.manager.start_async()
        active = self.root["sample:read"]
        self.store(
            "sample",
            """from pathlib import Path
async def apply(ctx):
    ctx.provide('read',lambda:2)
    (Path(__file__).parent / '__pycache__' / 'nested.py').write_bytes(b'value=1')
""",
        )
        with self.assertRaisesRegex(RuntimeError, "注册期间"):
            await self.manager.reload_async("sample")
        self.assertEqual(active(), 1)
        self.assertIsNone(FlatSnapshot.capture(folder.parent, 100000))
        (cache / "nested.py").unlink()
        (folder / "helper.so").touch()
        self.assertIsNone(FlatSnapshot.capture(folder.parent, 100000))

    async def test_only_python_changes_in_service_folder_invalidate_revision(self):
        root = await self.manager.start_async()
        entry = self.store(
            "sample",
            """async def apply(ctx):
    from pathlib import Path
    Path(__file__).with_name("data.txt").write_bytes(b"ok")
    ctx.provide("read",lambda:1)
""",
        )
        await self.manager.reload_async("sample")
        self.assertEqual(root["sample:read"](), 1)
        self.assertEqual(await self.manager.reload_changed_async(["sample"]), ())
        entry.with_name("helper.py").write_bytes(b"n=7")
        entry.write_bytes(b"from .helper import n\nasync def apply(ctx): ctx.provide('read',lambda:n)")
        self.assertEqual(await self.manager.reload_changed_async(["sample"]), ("sample",))
        self.assertEqual(root["sample:read"](), 7)

    async def test_reload_does_not_inherit_removed_grants(self):
        content = "async def apply(ctx): ctx.provide('read',lambda:1)"
        entry = self.store("sample", content)
        await self.manager.start_async()
        saved = self.root["sample:read"]
        manifest = entry.parent.parent / ".drifox-plugin/plugin.json"
        manifest.write_bytes(b'{"name":"sample","capabilities":[]}')
        with self.assertRaises(PermissionError):
            await self.manager.reload_async("sample")
        self.assertEqual(saved(), 1)
        entry.write_bytes(b"async def apply(ctx): pass")
        await self.manager.reload_async("sample")
        with self.assertRaises(PermissionError):
            saved()

    async def test_source_only_index_follows_new_injection_graph(self):
        from unittest.mock import patch

        root = self.root
        calls = []
        root.provide("read", lambda: calls)
        for key in ("first", "second"):
            self.store(key, "async def apply(ctx): ctx.provide('read',lambda:1)")
        body = """inject=['{key}:read']
async def apply(ctx):
    value=ctx['{key}:read']()
    ctx['root:read']().append(('{key}',value))
    ctx.provide("read",lambda:value)
"""
        self.store("client", body.format(key="first"), "first", "second", "root")
        self.store(
            "last",
            """inject=['client:read']
def apply(ctx):
    value=ctx['client:read']()
    ctx.provide('read',lambda:value*10)
""",
            "client",
        )
        await self.manager.start_async()
        with patch.object(self.manager, "_plan", wraps=self.manager._plan) as compute:
            self.store("client", body.format(key="second"), "first", "second", "root")
            await self.manager.reload_changed_async(["client"])
            self.store("first", "async def apply(ctx): ctx.provide('read',lambda:2)")
            await self.manager.reload_async("first")
            self.assertEqual(root["last:read"](), 10)
            self.store("second", "async def apply(ctx): ctx.provide('read',lambda:3)")
            await self.manager.reload_async("second")
            self.assertEqual(root["last:read"](), 30)
            self.assertEqual(calls, [("first", 1), ("second", 1), ("second", 3)])
            compute.assert_not_called()
            self.store("second", "async def apply(ctx, n): ctx.provide('read',lambda:n)", config=4)
            await self.manager.reload_async("second")
            compute.assert_called_once()
            self.assertEqual(root["last:read"](), 40)

    async def test_sync_to_mixed_reload_preserves_dependency_check(self):
        self.store("source", "def apply(ctx): ctx.provide('read',lambda:1)")
        self.store(
            "client",
            """inject=['source:read']
def apply(ctx):
    value=ctx['source:read']()
    if value==2: raise ValueError("refused")
    ctx.provide('read',lambda:value)
""",
            "source",
        )
        root = self.manager.start()
        self.store("source", "async def apply(ctx): ctx.provide('read',lambda:2)")
        with self.assertRaisesRegex(ValueError, "refused"):
            await self.manager.reload_async("source")
        self.assertEqual((root["source:read"](), root["client:read"]()), (1, 1))

    async def test_compensate_siblings_on_health_rejection(self):
        log = []
        self.root.provide("read", lambda: log)
        for key, prefix in (("app", "async "), ("other", "")):
            self.store(
                key,
                prefix
                + """def apply(ctx):
    log=ctx["root:read"]()
    log.append("start "+ctx.name)
    ctx.on_rollback(lambda:log.append("undo "+ctx.name))
""",
                "root",
            )
        self.store("z", "async def apply(ctx):pass\nasync def __drifox_health__():return False")
        with self.assertRaisesRegex(RuntimeError, "健康检查"):
            await self.manager.start_async()
        self.assertCountEqual(log, ["start app", "start other", "undo app", "undo other"])
        log.clear()
        self.store("z", "async def apply(ctx):pass")
        await self.manager.start_async()
        await self.manager.aclose()
        self.assertCountEqual(log, ["start app", "start other"])

    async def test_confined_source_checks_opened_windows_path_before_reading(self):
        import os
        from unittest.mock import patch

        from drifox_zero.loaders import _source_file

        if os.name != "nt":
            self.skipTest("仅 Windows 通过已打开的句柄核对路径")
        entry = self.store("sample", "async def apply(ctx): pass").resolve()
        with patch.object(Path, "resolve", side_effect=AssertionError("普通盘符不应再次打开路径")):
            self.assertEqual(_source_file.read_source(entry, 100, confined=True), entry.read_bytes())

        def redirected(handle, output, capacity, flags):
            output.value = "\\\\?\\" + str(entry.with_name("different.py"))
            return len(output.value)

        with patch.object(_source_file, "_final_path", redirected), patch.object(os, "read") as read:
            with self.assertRaises(PermissionError):
                _source_file.read_source(entry, 100, confined=True)
            read.assert_not_called()

    async def test_portable_read_retries_short_reads_and_closes_handles(self):
        import os
        from unittest.mock import patch
        from drifox_zero.loaders._source_file import read_source

        entry = self.store("sample", "async def apply(ctx): ctx.provide('read',lambda:2)")
        entry = entry.resolve()
        original = os.read
        descriptors = []

        def short_read(fd, limit):
            descriptors.append(fd)
            return original(fd, min(limit, 2))

        with patch.object(os, "O_NOFOLLOW_ANY", 0, create=True), patch.object(os, "read", short_read):
            self.assertEqual(read_source(entry, 100, confined=True), entry.read_bytes())
            self.assertEqual(read_source(entry, 5, confined=True), entry.read_bytes()[:5])
            previous = len(descriptors)
            self.assertEqual(read_source(entry), entry.read_bytes())
            self.assertEqual(len(descriptors), previous + 1)
            previous = len(descriptors)
            # 非受限入口也应按小文件大小读取，短读仍补齐到上限或文件尾。
            self.assertEqual(read_source(entry, 2 * 1024 * 1024), entry.read_bytes())
            self.assertEqual(read_source(entry, 5), entry.read_bytes()[:5])
            self.assertEqual(read_source(entry, 0), b"")
            self.assertGreater(len(descriptors), previous)
        self.assertTrue(descriptors)
        for fd in descriptors:
            with self.assertRaises(OSError):
                os.fstat(fd)

    async def test_load_compilation_failure_does_not_consume_previous_grant(self):
        entry = self.store("sample", "async def apply(ctx):ctx.provide('read',lambda:5)")
        root = await self.manager.start_async()
        read = root["sample:read"]
        entry.write_bytes(b"async def apply(ctx):\n  pass\n (")
        with self.assertRaises(SyntaxError):
            await self.manager.reload_async("sample")
        self.assertEqual(read(), 5)
        entry.write_bytes(b"async def apply(ctx):ctx.provide('read',lambda:6)")
        await self.manager.reload_async("sample")
        self.assertEqual(root["sample:read"](), 6)
        with self.assertRaises(PermissionError):
            read()

    async def test_real_replace_between_read_and_identity_check(self):
        import os
        from unittest.mock import patch

        entry = self.store("sample", "async def apply(ctx): ctx.provide('read',lambda:1)")
        root = await self.manager.start_async()
        next_file = self.path / "next.py"
        next_file.write_bytes(entry.read_bytes().replace(b"lambda:1", b"lambda:2"))
        old_stat = entry.stat()
        attempts = []
        original = os.read

        def read_and_replace(fd, size):
            raw = original(fd, size)
            if not attempts and os.path.samestat(os.fstat(fd), old_stat):
                attempts.append(fd)
                os.replace(next_file, entry)
            return raw

        with patch.object(os, "read", read_and_replace), self.assertRaises(OSError):
            await self.manager.reload_async("sample")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(root["sample:read"](), 1)
        if next_file.exists():
            # Windows 可拒绝替换仍打开的源文件。
            os.replace(next_file, entry)
        await self.manager.reload_async("sample")
        self.assertEqual(root["sample:read"](), 2)
