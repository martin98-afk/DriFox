"""独立引擎目录事务和依赖释放顺序。"""

import json
import tempfile
import unittest
from pathlib import Path

from drifox_zero import Context, PluginManager


class LifetimeTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = PluginManager(self.path)
        self.addCleanup(self.manager.close)

    def store(self, name, source, *deps):
        folder = self.path / name
        manifest = folder / ".drifox-plugin/plugin.json"
        entry = folder / "services/__init__.py"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        entry.parent.mkdir(exist_ok=True)
        caps = [f"service.{p}:read" for p in (name, *deps)]
        manifest.write_bytes(json.dumps({"name": name, "capabilities": caps}).encode())
        entry.write_bytes(source.encode())

    def test_trial(self):
        self.store("source", "def apply(ctx): ctx.provide('read', lambda: 1)")
        good = """inject = ['source:read']
def apply(ctx):
    n = ctx['source:read']()
    ctx.provide('read', lambda: n)
"""
        self.store("client", good, "source")
        root = self.manager.start()
        read = root["client:read"]
        seen = []
        root.inject("client:read", lambda x: seen.append(x["client:read"]()))
        self.store("client", good + "    raise ValueError('failed')", "source")
        with self.assertRaisesRegex(ValueError, "failed"):
            self.manager.reload_changed("client")
        self.assertEqual(read(), 1)
        self.store("source", "def apply(ctx): ctx.provide('read', lambda: 2)")
        self.store("client", good + "    if n == 2: raise ValueError('new peer')", "source")
        with self.assertRaisesRegex(ValueError, "new peer"):
            self.manager.start()
        self.assertEqual((read(), root["source:read"](), seen), (1, 1, [1]))
        self.store("client", good + "    assert n == 2", "source")
        self.manager.start()
        self.assertEqual(seen, [1, 2])
        with self.assertRaises(PermissionError):
            read()

    def test_downstream_first(self):
        root = Context()
        self.addCleanup(root.dispose)
        events = []

        def transform(ctx):
            ctx.provide("derived", lambda: 2)
            return lambda: events.append("transform")

        root.inject("derived", lambda ctx: lambda: events.append("leaf"))
        root.inject("source", transform)
        root.provide("source", lambda: 1)()
        self.assertEqual(events, ["leaf", "transform"])

    def test_trial_releases_failed_candidate_and_never_activates_effect(self):
        log = []
        root = self.manager.ctx
        root.provide("read", lambda: log)
        source = """inject = ['root:read']
def apply(ctx):
    log = ctx['root:read']()
    log.append('prepare')
    ctx.on_dispose(lambda: log.append('close'))
    ctx.effect(lambda: log.append('commit'))
    ctx.provide('read', lambda: 1)
"""
        self.store("client", source, "root")
        self.manager.start()
        self.store("client", source + "    raise ValueError('bad')", "root")
        with self.assertRaises(ValueError):
            self.manager.reload("client")
        self.assertEqual(log, ["prepare", "commit", "prepare", "close"])
        self.assertEqual(root["client:read"](), 1)
        self.manager.close()
        self.assertEqual(log.count("close"), 2)

    def test_saved_dependency_revoked_on_consumer_disposal(self):
        root = self.manager.ctx
        root.provide("a", lambda: "ok")
        saved = []
        stop = root.inject("a", lambda ctx: saved.append(ctx["a"]))
        self.assertEqual(saved[0](), "ok")
        stop()
        with self.assertRaises(PermissionError):
            saved[0]()

    def test_multi_hop_candidate_does_not_read_old_provider(self):
        self.store("z", "def apply(ctx): ctx.provide('read', lambda: 1)")
        self.store("b", "inject=['z:read']\ndef apply(ctx): ctx.provide('read', lambda: ctx['z:read']())", "z")
        code = "inject=['b:read']\ndef apply(ctx):\n    n = ctx['b:read']()\n    ctx.provide('read', lambda: n)\n"
        self.store("a", code, "b")
        root = self.manager.start()
        self.store("z", "def apply(ctx): ctx.provide('read', lambda: 2)")
        self.store("b", "inject=['z:read']\ndef apply(ctx): ctx.provide('read', lambda: ctx['z:read']() + 1)", "z")
        self.store("a", code + "    assert n == 3\n", "b")
        self.manager.start()
        self.assertEqual(root["a:read"](), 3)
