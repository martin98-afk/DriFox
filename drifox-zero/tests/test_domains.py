import unittest

from drifox_zero import Context


class DomainTests(unittest.TestCase):
    def setUp(self):
        self.root = Context()
        self.addCleanup(self.root.dispose)

    def test_service_view_tracks_missing_duplicate_and_withdrawn_services(self):
        from drifox_zero.capabilities.pool import _ServiceView

        root = self.root
        a, b = "service.root:a", "service.root:b"
        withdraw = root.provide("a", lambda: 1)
        with root.registry._lock:
            view = _ServiceView.from_services(root.registry, root._scope, (a, a, b))
            other = _ServiceView.from_services(root.registry, root._scope, (a, a))
        self.assertEqual(view.names(), [a])
        self.assertEqual(view.declared(), {a, b})
        self.assertEqual(other.names(), [a])
        saved = view[a]
        self.assertEqual(saved(), 1)
        root.provide("b", lambda: 2)
        self.assertEqual(view[b](), 2)
        self.assertNotIn(b, other)
        assert withdraw is not None
        withdraw()
        self.assertNotIn(a, view)
        self.assertNotIn(a, other)
        with self.assertRaises(PermissionError):
            saved()
        root.provide("a", lambda: 3)
        self.assertEqual(other[a](), 3)

    def test_scoped_name_and_shared_label(self):
        root = self.root
        a, b = root.isolate("db", "team"), root.isolate("db", "team")
        private = a.isolate("db")
        trace = []
        root.provide("db", lambda: 1)
        root.provide("log", lambda: 42)

        def run(ctx):
            trace.append([ctx["root:db"](), ctx["root:log"]()])
            return lambda: trace.append("end")

        fork = b.plugin(run, name="worker", inject=["root:db", "root:log"])
        self.assertEqual(fork.status, "waiting")
        a.provide("db", lambda: 2)
        self.assertIsNone(private.get("db"))
        saved = b["db"]
        a.dispose()
        self.assertEqual(root["db"](), 1)
        with self.assertRaises(PermissionError):
            saved()
        self.assertIsNone(b.get("db"))
        self.assertEqual(trace, [[2, 42], "end"])
        self.assertEqual(fork.status, "waiting")

    def test_reconfigure(self):
        root = self.root
        trace = []

        def start(ctx):
            trace.append("start")
            return lambda: trace.append("stop")

        root.provide("a", lambda: 1)
        root.provide("b", lambda: 2)
        fork = root.plugin(start, inject=["root:a", "root:b"])
        fork.set_inject(["root:b", "root:a"])
        self.assertEqual(trace, ["start"])
        fork.set_inject(["root:a", "root:c"])
        self.assertEqual(fork.status, "waiting")
        root.provide("c", lambda: 3)
        fork.dispose()
        self.assertFalse(root.registry._effects)
        self.assertEqual(trace, ["start", "stop"] * 2)

    def test_invalid_new_dependency_keeps_old_binding(self):
        self.root.provide("read", lambda: 1)
        fork = self.root.plugin(lambda ctx: None, inject="root:read")
        with self.assertRaises(PermissionError):
            fork.set_inject("root:invalid-id")
        self.assertEqual(fork.status, "active")
        self.assertEqual(fork.required, ("root:read",))

    def test_graph_deduplicates_bindings_and_does_not_read_values(self):
        def secret():
            raise AssertionError("诊断不应调用服务")

        self.root.provide("a", secret)
        fork = self.root.plugin(lambda ctx: None, name="client", inject=["root:a", "root:b"])
        graph = self.root.snapshot()
        self.assertEqual(graph["services"], [{"plugin": "root", "id": "service.root:a"}])
        self.assertEqual(graph["bindings"], [fork.snapshot()])
        self.assertEqual(graph["bindings"][0]["missing"], ["service.root:b"])
        fork.dispose()
        self.assertFalse(self.root.snapshot()["bindings"])

    def test_domain_labels_and_audit_do_not_grow_with_retired_tenants(self):
        import gc

        from drifox_zero.capabilities import catalog

        root = self.root
        for i in range(1000):
            child = root.isolate("db", i)
            child.provide("db", lambda: 1)
            self.assertEqual(child["db"](), 1)
            cid = child.snapshot()["services"][0]["id"]
            self.assertIsNone(catalog.get(str(cid)))
            child.dispose()
        child = cid = None
        gc.collect()
        self.assertFalse(root.registry._realms)
        self.assertEqual(len(root.registry._audited), 1)

    def test_repeated_service_lookup_tracks_epochs_and_does_not_keep_implementation(self):
        import gc
        import weakref

        root = self.root
        provider = self.root.isolate("unrelated")

        def action(*, number):
            return number + 1

        reference = weakref.ref(action)
        withdraw = provider.provide("a", action)
        assert withdraw is not None
        del action
        saved = root["root:a"]
        self.assertEqual(root.get("a")(number=1), 2)
        with root.registry._lock:
            root._scope.restrict(frozenset())
            root._scope.restrict(frozenset({"service.root:a"}))
        with self.assertRaises(PermissionError):
            saved(number=2)
        current = root["a"]
        self.assertEqual(current(number=2), 3)
        withdraw()
        gc.collect()
        self.assertIsNone(reference())
        self.assertIsNone(root.get("a"))
        provider.provide("a", lambda: 5)
        self.assertEqual(root["a"](), 5)
        with self.assertRaises(PermissionError):
            current(number=2)
        root.dispose()
        with self.assertRaises(PermissionError):
            root["a"]()

    def test_short_service_view_refreshes_without_reviving_old_grants(self):
        root = self.root
        remove = root.provide("a", lambda: 1)
        assert remove is not None
        root.provide("b", lambda: 2)
        keys = ("service.root:a", "service.root:b")
        pool = root._view(keys)
        old, other = (pool[key] for key in keys)
        remove()
        self.assertIs(pool[keys[1]], other)
        self.assertNotIn(keys[0], pool)
        root.provide("a", lambda: 3)
        self.assertEqual(pool[keys[0]](), 3)
        with self.assertRaises(PermissionError):
            old()
        with root.registry._lock:
            root._scope.restrict(frozenset(keys[:1]))
        self.assertNotIn(keys[1], pool)
        with self.assertRaises(PermissionError):
            other()
        self.assertEqual(pool[keys[0]](), 3)
