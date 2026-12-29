"""独立引擎从无 Python 包入口的目录试载服务，验证跨代调用、权限和回收。"""

import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from drifox_zero import PluginManager
from drifox_zero.loaders._stdio_service import RUNTIME_ENV
from drifox_zero.loaders.process_service import ServiceError

_SOURCE = """
import json, os, sys
print('[0,true,["read"]]', flush=True)
for line in sys.stdin.buffer:
    seq, action, args, kwargs = json.loads(line)
    value = [VERSION, os.getenv("DRIFOX_SERVICE_RUNTIMES"), os.getenv("DRIFOX_TEST_SECRET")]
    print(json.dumps([seq, True, True if action == "@health" else value]), flush=True)
"""


class StdioDirectoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = base / "plugins/worker"
        self.entry = self.path / "services/main.py"
        self.entry.parent.mkdir(parents=True)
        self.store(1)
        manifest = self.path / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir()
        spec = {"actions": ["read"], "stdio": {"runtime": "python", "entry": "main.py"}}
        info = {"name": "worker", "capabilities": ["service.worker:read"], "service_process": spec}
        manifest.write_bytes(json.dumps(info).encode())
        self.enterContext(patch.dict(os.environ, {"DRIFOX_TEST_SECRET": "hidden", RUNTIME_ENV: self.grant(self.path)}))
        self.manager = PluginManager(self.path.parent)
        self.addAsyncCleanup(self.manager.aclose)

    @staticmethod
    def grant(path):
        return json.dumps({str(path): {"python": sys.executable}})

    def store(self, version, prefix=""):
        self.entry.write_bytes((f"VERSION = {version}\n" + prefix + _SOURCE).encode())

    async def test_updates_keep_handle_but_failed_candidates_cannot_replace_worker(self):
        ctx = await self.manager.start_async()
        read = ctx["worker:read"]
        self.assertEqual(await read(), [1, None, None])
        worker = ctx.registry._service_scopes["worker"].worker
        first = worker._current.active.process
        self.store(2)
        await self.manager.reload_async("worker")
        current = self.manager.get_plugin("worker")
        second = worker._current.active.process
        self.assertIsNot(first, second)
        self.assertEqual(await read(), [2, None, None])
        self.entry.write_bytes(_SOURCE.replace('["read"]', '["other"]').encode())
        for failure in ("wrong-exports", "missing-entry"):
            with self.subTest(failure=failure):
                if failure == "missing-entry":
                    self.entry.unlink()
                with self.assertRaises(ServiceError):
                    await self.manager.reload_async("worker")
                self.assertIs(self.manager.get_plugin("worker"), current)
                self.assertEqual(await read(), [2, None, None])
        self.store(3)
        await self.manager.reload_async("worker")
        self.assertEqual(await read(), [3, None, None])
        third = worker._current.active.process
        await self.manager.unload_async("worker")
        for process in (first, second, third):
            self.assertIsNotNone(process.poll())
        with self.assertRaises(PermissionError):
            await read()

    async def test_same_name_in_another_directory_does_not_authorize_execution(self):
        other = self.path.parents[1] / "other/worker"
        other.mkdir(parents=True)
        marker = other / "started"
        self.store(1, f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        with patch.dict(os.environ, {RUNTIME_ENV: self.grant(other)}):
            with self.assertRaises(ServiceError):
                await self.manager.start_async()
        self.assertFalse(marker.exists())
        self.assertIsNone(self.manager.get_plugin("worker"))
        ctx = await self.manager.start_async()
        self.assertTrue(marker.exists())
        self.assertEqual(await ctx["worker:read"](), [1, None, None])

    async def test_cancel_during_handshake_never_publishes_late_candidate(self):
        ctx = await self.manager.start_async()
        read = ctx["worker:read"]
        worker = ctx.registry._service_scopes["worker"].worker
        started = self.path / "started"
        release = self.path / "release"
        self.store(
            2,
            "from pathlib import Path\nimport time\n"
            f"Path({str(started)!r}).touch()\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n",
        )
        pending = asyncio.create_task(self.manager.reload_async("worker"))
        try:
            async with asyncio.timeout(4):
                while not started.exists():
                    await asyncio.sleep(0.01)
            self.assertEqual(await read(), [1, None, None])
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        finally:
            release.touch()
            await asyncio.gather(pending, return_exceptions=True)
        self.assertTrue(await asyncio.to_thread(worker._settled.wait, 5))
        self.assertEqual(await read(), [1, None, None])
        await self.manager.reload_async("worker")
        self.assertEqual(await read(), [2, None, None])
