"""独立引擎目录事件的定向重载、配置热更新和失败隔离。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, patch

from drifox_zero import PluginManager


class ChangedBatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manager = PluginManager(self.root)
        self.addCleanup(self.manager.close)

    def plugin(self, name, value, **extra):
        folder = self.root / name
        entry = folder / "services/__init__.py"
        manifest = folder / ".drifox-plugin/plugin.json"
        entry.parent.mkdir(parents=True, exist_ok=True)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        info = {"name": name, "capabilities": [f"service.{name}:read"], **extra}
        manifest.write_bytes(json.dumps(info).encode())
        entry.write_bytes(f'def apply(ctx): ctx.provide("read", lambda: {value})'.encode())
        return entry, manifest

    def test_forced_reload_reexecutes_unchanged_source_and_replans_on_permission_change(self):
        _, manifest = self.plugin("panel", 1)
        ctx = self.manager.start()
        old = ctx["panel:read"]
        with patch.object(self.manager, "_plan", wraps=self.manager._plan) as plan:
            self.manager.reload("panel")
            plan.assert_not_called()
            with self.assertRaises(PermissionError):
                old()
            active = ctx["panel:read"]
            manifest.write_bytes(b'{"name":"panel","capabilities":[]}')
            with self.assertRaises(PermissionError):
                self.manager.reload("panel")
            plan.assert_called_once()
            self.assertEqual(active(), 1)

    def test_single_file_reload_checks_manifest_and_entry_again_after_apply(self):
        entry, manifest = self.plugin("panel", 1)
        ctx = self.manager.start()
        active = ctx["panel:read"]
        for target in (manifest, entry):
            for reload in (self.manager.reload, self.manager.reload_changed):
                with self.subTest(target=target.name, reload=reload.__name__):
                    self.plugin("panel", 1)
                    entry.write_bytes(
                        (
                            "from pathlib import Path\ndef apply(ctx):\n"
                            '    ctx.provide("read", lambda: 2)\n'
                            f'    Path({str(target)!r}).write_bytes(b"changed")\n'
                        ).encode()
                    )
                    with self.assertRaisesRegex(RuntimeError, "注册期间"):
                        reload("panel")
                    self.assertEqual(active(), 1)
                    self.assertEqual(ctx["panel:read"](), 1)

    def test_batch_snapshot_budget_falls_back_without_losing_entries(self):
        from drifox_zero import manager

        first, manifest = self.plugin("first", 1)
        self.plugin("second", 2)
        self.plugin("third", 3)
        limit = len(first.read_bytes()) + len(manifest.read_bytes()) + 1
        with patch.object(manager, "_BATCH_SOURCE_LIMIT", limit):
            snapshots = {}
            plugins = self.manager._scan(snapshots)
            self.assertEqual(list(plugins), ["first", "second", "third"])
            self.assertEqual(list(snapshots), ["first"])
            ctx = self.manager.start()
            for index, name in enumerate(plugins, 1):
                self.assertEqual(ctx[f"{name}:read"](), index)
                self.plugin(name, index + 10)
            self.assertEqual(self.manager.reload_changed(plugins), tuple(plugins))
            self.assertEqual([ctx[f"{name}:read"]() for name in plugins], [11, 12, 13])

    def test_later_service_cannot_replace_earlier_manifest_during_batch(self):
        _, manifest = self.plugin("first", 1)
        second, _ = self.plugin("second", 2)
        ctx = self.manager.start()
        self.plugin("first", 3)
        second.write_bytes(
            (
                "from pathlib import Path\ndef apply(ctx):\n"
                '    ctx.provide("read", lambda: 4)\n'
                f'    Path({str(manifest)!r}).write_bytes(b"{{}}")\n'
            ).encode()
        )
        with self.assertRaisesRegex(RuntimeError, "注册期间"):
            self.manager.reload_changed(["first", "second"])
        self.assertEqual((ctx["first:read"](), ctx["second:read"]()), (1, 2))

    def test_selective_event_batch_is_atomic_and_ignores_duplicates(self):
        first, _ = self.plugin("first", 1)
        second, _ = self.plugin("second", 2)
        _, unrelated = self.plugin("third", 3)
        ctx = self.manager.start()
        before = ctx["first:read"]
        original = first.stat()
        unrelated.write_bytes(b"{")
        with patch.object(self.manager, "_read", wraps=self.manager._read) as read:
            self.assertEqual(self.manager.reload_changed(["first", "first"]), ())
            read.assert_called_once_with("first", capture=ANY, remaining=2 * 1024 * 1024)
        first.write_bytes(first.read_bytes().replace(b"1", b"4"))
        os.utime(first, ns=(original.st_atime_ns, original.st_mtime_ns))
        second.write_bytes(b"def apply(ctx): raise RuntimeError('broken')")
        with self.assertRaisesRegex(RuntimeError, "broken"):
            self.manager.reload_changed(["first", "second"])
        self.assertEqual((before(), ctx["second:read"]()), (1, 2))
        self.plugin("second", 5)
        self.assertEqual(self.manager.reload_changed(["second", "first", "second"]), ("second", "first"))
        self.assertEqual((ctx["first:read"](), ctx["second:read"](), ctx["third:read"]()), (4, 5, 3))
        with self.assertRaises(PermissionError):
            before()
        self.assertEqual(self.manager.reload_changed(["first", "second"]), ())

    def test_structural_changes_recheck_dependencies_before_reactivation(self):
        self.plugin("client", 1, dependencies={"plugins": {"source": "*"}})
        ctx = self.manager.start()
        self.assertIsNone(ctx.get("client:read"))
        self.plugin("client", 2, dependencies={"plugins": {"source": "*"}})
        self.manager.reload_changed("client")
        self.assertIsNone(ctx.get("client:read"))
        source, _ = self.plugin("source", 1)
        self.manager.reload_changed("source")
        self.assertEqual(ctx["client:read"](), 2)
        source.unlink()
        self.manager.reload_changed("source")
        self.assertIsNone(ctx.get("client:read"))

    def test_accepted_config_keeps_service_identity_and_other_changes_stage_first(self):
        entry, manifest = self.plugin("panel", 1, config={"color": False, "port": 1})
        entry.write_bytes(
            b"def apply(ctx, config):\n"
            b'    if config["port"] < 0: raise ValueError("invalid")\n'
            b"    state = dict(config)\n"
            b'    ctx.accept(lambda new: state.update(new), keys="color")\n'
            b'    ctx.provide("read", lambda: (state["color"], state["port"]))\n'
        )
        ctx = self.manager.start()
        read = ctx["panel:read"]
        info = json.loads(manifest.read_bytes())

        def change(color, port):
            info["config"] = {"color": color, "port": port}
            manifest.write_bytes(json.dumps(info).encode())

        change(0, 1)
        self.assertEqual(self.manager.reload_changed("panel"), ("panel",))
        self.assertIs(type(read()[0]), int)
        change("red", 1)
        self.manager.start()
        self.assertEqual(read(), ("red", 1))
        change("green", -1)
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.manager.reload_changed("panel")
        self.assertEqual(read(), ("red", 1))
        change("green", 2)
        self.manager.reload_changed("panel")
        self.assertEqual(ctx["panel:read"](), ("green", 2))
        with self.assertRaises(PermissionError):
            read()

    def test_overlapping_operations_cannot_publish_after_shutdown(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from drifox_zero.loaders import service_loader

        self.plugin("panel", 1)
        staged, resume = Event(), Event()
        original = service_loader._stage

        def pause(*args, **kwargs):
            original(*args, **kwargs)
            staged.set()
            self.assertTrue(resume.wait(5))

        with patch.object(service_loader, "_stage", pause), ThreadPoolExecutor(1) as executor:
            pending = executor.submit(self.manager.reload_changed, ["panel"])
            try:
                self.assertTrue(staged.wait(5))
                with self.assertRaisesRegex(RuntimeError, "正在更新"):
                    self.manager.unload("panel")
                self.manager.close()
            finally:
                resume.set()
            with self.assertRaisesRegex(RuntimeError, "已关闭"):
                pending.result(timeout=5)
        self.assertIsNone(self.manager.get_plugin("panel"))
        self.assertFalse(self.manager.ctx.registry.registered())
        self.assertFalse(self.manager.ctx.registry._service_scopes)

    def test_permission_change_cannot_be_accepted_as_config(self):
        entry, manifest = self.plugin("panel", 1, config={"text": "old"})
        entry.write_bytes(
            b"def apply(ctx, config):\n"
            b"    ctx.accept(lambda new: config.update(new))\n"
            b'    if config["text"] == "old": ctx.provide("read", lambda: 1)\n'
        )
        ctx = self.manager.start()
        read = ctx["panel:read"]
        manifest.write_bytes(b'{"name":"panel","capabilities":[],"config":{"text":"new"}}')
        self.manager.reload_changed("panel")
        self.assertIsNone(ctx.get("panel:read"))
        with self.assertRaises(PermissionError):
            read()
