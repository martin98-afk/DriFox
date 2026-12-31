"""异步目录在重复通知、批量更新与卸载时复用依赖计划并释放旧上下文。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from weakref import ref

from drifox_zero import PluginManager


class DirectoryRetirementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = PluginManager(self.root)
        self.addAsyncCleanup(self.manager.aclose)

    def store(self, name, source, *capabilities):
        folder = self.root / name
        (folder / ".drifox-plugin").mkdir(parents=True)
        (folder / "services").mkdir()
        manifest = {"name": name, "capabilities": [f"service.{key}:read" for key in (name, *capabilities)]}
        (folder / ".drifox-plugin/plugin.json").write_bytes(json.dumps(manifest).encode())
        entry = folder / "services/__init__.py"
        entry.write_bytes(source)
        return entry

    async def test_empty_execution_releases_context_and_preserves_signal(self):
        self.store("demo", b"async def apply(ctx): pass")
        await self.manager.start_async()
        scope = self.manager.ctx.registry._service_scopes["demo"]
        run = scope.execution
        context = run.ctx
        previous = ref(context)
        await self.manager.unload_async("demo")
        self.assertTrue(context.closed)
        self.assertIs(context.signal, run.signal)
        self.assertTrue(context.signal.is_set())
        self.assertIsNone(scope.execution)
        with self.assertRaises(RuntimeError):
            context.on_dispose_async(lambda: None)
        del context
        self.assertIsNone(previous())

    async def test_unchanged_and_source_only_batches_keep_order_and_retry_atomically(self):
        source = b"async def apply(ctx): ctx.provide('read', lambda: 1)"
        left, right = (self.store(key, source) for key in ("left", "right"))
        self.store(
            "total",
            b"inject = ['left:read', 'right:read']\n"
            b"async def apply(ctx):\n"
            b"    n = ctx['left:read']() + ctx['right:read']()\n"
            b"    ctx.provide('read', lambda: n)",
            "left",
            "right",
        )
        root = await self.manager.start_async()
        self.assertEqual(root["total:read"](), 2)
        names = ["right", "absent", "left", "left"]
        previous = self.manager._plugins
        with patch.object(self.manager, "_plan", wraps=self.manager._plan) as compute:
            self.assertEqual(await self.manager.reload_changed_async(names), ())
            self.assertIs(self.manager._plugins, previous)
            left.write_bytes(source.replace(b"1", b"3"))
            right.write_bytes(b"invalid (")
            with self.assertRaises(SyntaxError):
                await self.manager.reload_changed_async(names)
            self.assertIs(self.manager._plugins, previous)
            self.assertEqual(root["total:read"](), 2)
            right.write_bytes(source.replace(b"1", b"4"))
            self.assertEqual(await self.manager.reload_changed_async(names), ("right", "left"))
            self.assertEqual(root["total:read"](), 7)
            compute.assert_not_called()
            self.store("new", source)
            self.assertEqual(await self.manager.reload_changed_async(["new"]), ("new",))
            compute.assert_called_once()
            compute.reset_mock()
            left.write_bytes(source.replace(b"1", b"5"))
            manifest = right.parent.parent / ".drifox-plugin/plugin.json"
            manifest.write_bytes(b'{"name":"right","capabilities":[]}')
            with self.assertRaises(PermissionError):
                await self.manager.reload_changed_async(["left", "right"])
            compute.assert_called_once()
            self.assertEqual(root["total:read"](), 7)
