"""可在只安装标准库的解释器中执行。"""

import gc
import json
import sys
import tempfile
import unittest
import weakref
from pathlib import Path

from drifox_zero import Context, PluginManager, Service


class LifecycleTests(unittest.TestCase):
    def test_dependency_replacement_cleanup_and_revoke(self):
        ctx = Context()
        log = []

        def consumer(scope):
            current = scope["source:read"]()
            log.append(("start", current))
            scope.provide("twice", lambda: current * 2)
            scope.once("change", lambda: log.append("once"))
            return lambda: log.append(("stop", current))

        def producer(scope, value):
            scope.provide("read", lambda: value)

        child = ctx.plugin(consumer, name="derived", inject="source:read")
        self.assertEqual(child.status, "waiting")
        parent = ctx.plugin(producer, 3, name="source")
        self.assertEqual(child.status, "active")
        old = ctx["derived:twice"]
        self.assertEqual(old(), 6)
        ctx.emit("change")
        ctx.emit("change")
        parent.update(4)
        with self.assertRaises(PermissionError):
            old()
        self.assertEqual(ctx["derived:twice"](), 8)
        parent.dispose()
        self.assertEqual(child.status, "waiting")
        self.assertIsNone(ctx.get("derived:twice"))
        ctx.emit("change")
        ctx.dispose()
        self.assertEqual(child.status, "disposed")
        self.assertEqual(log, [("start", 3), "once", ("stop", 3), ("start", 4), ("stop", 4)])

    def test_forks_isolation_effect_and_accept(self):
        log = []

        class Counter(Service):
            def start(self):
                log.append("start")

            def __call__(self):
                return len(log)

            def stop(self):
                log.append("stop")

        def start(ctx, cfg):
            ctx.provide("count", Counter())
            ctx.accept(log.append)
            ctx.effect(lambda: lambda: log.append("release"))
            return lambda: log.append("dispose")

        ctx = Context()
        plugin = ctx.plugin(start, 0, name="test")
        other = ctx.isolate()
        self.assertIsNone(other.get("test:count"))
        plugin.update("accept")
        self.assertEqual(ctx["test:count"](), 2)
        ctx.dispose()
        plugin.dispose()
        self.assertTrue(other.closed)
        self.assertEqual(log, ["start", "accept", "dispose", "release", "stop"])

    def test_closed_isolation_releases_parent_subscription_and_children(self):
        root = Context()
        self.addCleanup(root.dispose)
        released = []
        refs = []
        for i in range(100):
            child = root.isolate()
            refs.append(weakref.ref(child))
            child.on_dispose(lambda i=i: released.append(i))
            child.dispose()
            child.dispose()
            del child
        gc.collect()
        self.assertEqual(len(root._scope._callbacks), 0)
        self.assertFalse(any(ref() for ref in refs))
        self.assertEqual(released, list(range(100)))
        active = root.isolate()
        root.dispose()
        self.assertTrue(active.closed)

    def test_failed_parent_never_activates_nested_publications_or_dependencies(self):
        root = Context()
        self.addCleanup(root.dispose)
        root.provide("ready", lambda: True)
        hits = []
        root.plugin(lambda ctx: hits.append(ctx["child:work"]()), name="observer", inject="child:work")

        def child(ctx):
            ctx.provide("work", lambda: "visible")
            ctx.effect(lambda: hits.append("effect"))

        def mount(ctx, fail):
            ctx.plugin(child, name="child")
            ctx.plugin(lambda branch: hits.append("bound"), name="nested", inject="root:ready")
            if fail:
                raise ValueError("registration failed")

        with self.assertRaises(ValueError):
            root.plugin(mount, True, name="parent")
        self.assertEqual(hits, [])
        self.assertIsNone(root.get("child:work"))
        parent = root.plugin(mount, False, name="parent")
        self.assertEqual(hits, ["visible", "effect", "bound"])
        self.assertEqual(root["child:work"](), "visible")
        parent.dispose()
        self.assertIsNone(root.get("child:work"))

    def test_nested_service_conflict_never_exposes_partial_publication(self):
        ctx = Context()
        self.addCleanup(ctx.dispose)
        states = []

        def observe(child):
            states.append(tuple(child.get(key) is not None for key in ("first:read", "second:read")))

        def mount(parent):
            parent.plugin(lambda child: child.provide("read", lambda: 1), name="first")
            parent.plugin(lambda child: child.provide("read", lambda: 2), name="second")

        ctx.plugin(observe, optional=["first:read", "second:read"])
        conflict = ctx.plugin(lambda child: child.provide("read", lambda: 0), name="second")
        with self.assertRaises(RuntimeError):
            ctx.plugin(mount)
        self.assertEqual(states, [(False, False), (False, True)])
        self.assertIsNone(ctx.get("first:read"))
        conflict.dispose()
        states.clear()
        ctx.plugin(mount)
        self.assertEqual(states, [(True, True)])

    def test_partial_apply_releases_acquired_resources(self):
        ctx = Context()
        log = []

        def start(child):
            child.on_dispose(lambda: log.append(1))
            child.provide("work", lambda: 5)
            raise ValueError("aborted")

        with self.assertRaises(ValueError):
            ctx.plugin(start, name="bad")
        self.assertIsNone(ctx.get("bad:work"))
        self.assertEqual(log, [1])

    def test_failed_registration_is_never_seen_by_consumers(self):
        ctx = Context()
        self.addCleanup(ctx.dispose)
        hits = []
        wait = ctx.plugin(lambda child: hits.append(child["source:read"]()), name="client", inject="source:read")

        def failed(scope):
            scope.provide("read", lambda: "incomplete")
            raise RuntimeError("no second operation")

        with self.assertRaises(RuntimeError):
            ctx.plugin(failed, name="source")
        self.assertEqual(wait.status, "waiting")
        self.assertEqual(hits, [])

    def test_optional_dependency_rebinds_and_disposes_children(self):
        ctx = Context()
        self.addCleanup(ctx.dispose)
        transitions = []

        def consumer(scope):
            lookup = scope.get("option:value")
            value = lookup() if lookup else "default"
            scope.plugin(lambda child: child.on("tick", lambda: transitions.append(value)), name="nested")

        receiver = ctx.plugin(consumer, name="receiver", optional=["option:value"])
        ctx.emit("tick")
        provider = ctx.plugin(lambda child: child.provide("value", lambda: "provided"), name="option")
        ctx.emit("tick")
        provider.dispose()
        ctx.emit("tick")
        receiver.dispose()
        ctx.emit("tick")
        self.assertEqual(transitions, ["default", "provided", "default"])

    def test_service_lifetime_is_bound_to_its_publication(self):
        ctx = Context()
        log = []

        class Reader(Service):
            def start(self):
                log.append("start")

            def __call__(self):
                return 10

            def stop(self):
                log.append("stop")

        remove = ctx.provide("read", Reader())
        old = ctx["read"]
        self.assertEqual(old(), 10)
        remove()
        self.assertEqual(log, ["start", "stop"])
        with self.assertRaises(PermissionError):
            old()
        remove()
        ctx.dispose()
        self.assertEqual(log, ["start", "stop"])


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = PluginManager(self.root)
        self.addCleanup(self.manager.close)

    def plugin(self, name, caps, code):
        path = self.root / name
        manifest = path / ".drifox-plugin/plugin.json"
        entry = path / "services/__init__.py"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        entry.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_bytes(json.dumps({"name": name, "api_version": 2, "capabilities": caps}).encode())
        entry.write_bytes(code.encode())
        return entry

    def test_root_context_disposal_unloads_directory_plugins(self):
        self.plugin("source", ["service.source:read"], "def apply(ctx): ctx.provide('read', lambda: 7)")
        ctx = self.manager.start()
        self.assertTrue(self.manager.is_initialized())
        self.assertEqual(ctx["source:read"](), 7)
        key = f"_drifox_services_{ctx.registry._service_scopes['source'].generation}"
        self.assertIn(key, sys.modules)
        ctx.dispose()
        self.manager.close()
        self.assertFalse(self.manager.is_initialized())
        self.assertIsNone(self.manager.get_plugin("source"))
        self.assertNotIn(key, sys.modules)
        self.assertFalse(ctx.registry._service_scopes)
        self.assertFalse(ctx.registry.registered())

    def test_release_does_not_remove_a_replacement_with_the_same_import_name(self):
        from types import ModuleType

        entry = self.plugin(
            "store",
            ["service.store:read"],
            "from . import helper\ndef apply(ctx): ctx.provide('read', lambda: helper.__name__)",
        )
        entry.with_name("helper.py").write_bytes(b"")
        ctx = self.manager.start()
        name = ctx["store:read"]()
        self.addCleanup(sys.modules.pop, name, None)
        replacement = sys.modules[name] = ModuleType(name)
        self.manager.unload("store")
        self.assertIs(sys.modules.get(name), replacement)

    def test_reload_from_disk(self):
        initial = set(sys.modules)
        self.plugin(
            "consumer",
            ["service.source:read", "service.consumer:run"],
            'inject = ["source:read"]\ndef apply(ctx):\n    ctx.provide("run", lambda: ctx["source:read"]() * 2)\n',
        )
        source = self.plugin(
            "source",
            ["service.source:read"],
            'from .value import value\ndef register_services(pool):\n    pool.provide("service.source:read", lambda: value)\n',
        )
        value = source.with_name("value.py")
        value.write_bytes(b"value = 7\n")
        ctx = self.manager.start()
        self.assertEqual(ctx["consumer:run"](), 14)
        old = ctx["source:read"]
        value.write_bytes(b"value = ?\n")
        with self.assertRaises(SyntaxError):
            self.manager.reload("source")
        self.assertEqual(old(), 7)
        value.write_bytes(b"value = 8\n")
        self.manager.reload("source")
        with self.assertRaises(PermissionError):
            old()
        self.assertEqual(ctx["consumer:run"](), 16)
        self.manager.unload("source")
        self.assertIsNone(ctx.get("consumer:run"))
        self.manager.enable("source")
        self.assertEqual(ctx["consumer:run"](), 16)
        self.manager.close()
        self.assertFalse([k for k in set(sys.modules) - initial if k.startswith("_drifox_services_")])

    def test_whole_directory_rescan_is_transactional(self):
        first = self.plugin("first", ["service.first:read"], 'def apply(ctx): ctx.provide("read", lambda: 1)\n')
        second = self.plugin("second", ["service.second:read"], 'def apply(ctx): ctx.provide("read", lambda: 2)\n')
        ctx = self.manager.start()
        self.assertIs(ctx, self.manager.start())
        old = ctx["first:read"]
        modules = {key for key in sys.modules if key.startswith("_drifox_services_")}
        first.write_bytes(b'def apply(ctx): ctx.provide("read", lambda: 3)\n')
        second.write_bytes(b'def apply(ctx): raise ValueError("broken")\n')
        with self.assertRaisesRegex(ValueError, "broken"):
            self.manager.start()
        self.assertEqual(old(), 1)
        self.assertEqual(ctx["second:read"](), 2)
        self.assertEqual(modules, {key for key in sys.modules if key.startswith("_drifox_services_")})
        second.write_bytes(b'def apply(ctx): ctx.provide("read", lambda: 4)\n')
        self.manager.start()
        with self.assertRaises(PermissionError):
            old()
        self.assertEqual(ctx["first:read"](), 3)
        self.assertEqual(ctx["second:read"](), 4)
        second.unlink()
        self.manager.start()
        self.assertIsNone(ctx.get("second:read"))

    def test_optional_reader_sees_one_snapshot_for_two_directory_replacements(self):
        files = [
            self.plugin(name, [f"service.{name}:read"], "def apply(ctx): ctx.provide('read', lambda: 1)")
            for name in ("left", "right")
        ]
        ctx = self.manager.start()
        states = []
        ctx.inject(
            [],
            lambda child: states.append((child["left:read"](), child["right:read"]())),
            optional=["left:read", "right:read"],
        )
        for entry in files:
            entry.write_bytes(b"def apply(ctx): ctx.provide('read', lambda: 2)")
        self.manager.start()
        self.assertEqual(states, [(1, 1), (2, 2)])

    def test_failed_initial_scan_does_not_leave_partial_services(self):
        self.plugin("a", ["service.a:read"], 'def apply(ctx): ctx.provide("read", lambda: 1)\n')
        self.plugin("b", [], 'def apply(ctx): raise ValueError("broken")\n')
        with self.assertRaises(ValueError):
            self.manager.start()
        self.assertFalse(self.manager.is_initialized())
        self.assertIsNone(self.manager.ctx.get("a:read"))
        self.assertEqual(self.manager.ctx.registry._service_scopes, {})

    def test_rejects_directory_escape_and_non_boolean_component(self):
        with self.assertRaises(ValueError):
            self.manager.reload("")
        with self.assertRaises(ValueError):
            self.manager.reload("../escape")
        entry = self.plugin("safe", [], "def apply(ctx): pass\n")
        manifest = self.root / "safe/.drifox-plugin/plugin.json"
        manifest.write_bytes(b'{"name":"safe", "components":{"services":"false"}}')
        with self.assertRaises(ValueError):
            self.manager.start()
        manifest.write_bytes(b'{"name":"safe"}')
        outside = self.root / "outside.py"
        entry.rename(outside)
        try:
            entry.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            self.manager.start()

    def test_cannot_publish_foreign_or_undeclared_service(self):
        for cid in ("service.other:read", "service.source:read"):
            self.plugin("source", [], f'def apply(ctx):\n    ctx.provide("{cid}", lambda: 1)\n')
            with self.assertRaises(PermissionError):
                self.manager.reload("source")
            self.assertIsNone(self.manager.ctx.get(cid))


if __name__ == "__main__":
    unittest.main()
