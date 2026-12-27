"""配置变化和试载事件只影响对应的挂载实例。"""

import unittest
from contextlib import ExitStack

from drifox_zero import Context


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Context()
        self.addCleanup(self.root.dispose)

    def test_config_snapshot_releases_retired_objects_without_cyclic_gc(self):
        import gc
        import weakref

        from drifox_zero.context import _UNSET, _config_snapshot

        class Token:
            pass

        enabled = gc.isenabled()
        gc.disable()
        try:
            token = Token()
            ref = weakref.ref(token)
            shared = [token]
            config = {"first": shared, "other": shared}
            config["loop"] = config
            snapshot = _config_snapshot(config)
            self.assertIs(snapshot["first"], snapshot["other"])
            self.assertIsNot(snapshot["first"], shared)
            self.assertIs(snapshot["loop"], _UNSET)
            config.clear()
            del config, token, shared, snapshot
            self.assertIsNone(ref())
        finally:
            if enabled:
                gc.enable()

    def test_injected_and_nested_services_close_before_deferred_notifications(self):
        from drifox_zero.capabilities.injection import defer_injections

        def mount(ctx):
            value = ctx["root:source"]()
            ctx.provide("render", lambda: value)
            ctx.plugin(lambda child: child.provide("text", lambda: value), name="label")

        remove = self.root.provide("source", lambda: 1)
        self.root.plugin(mount, name="view", inject="root:source")
        saved = self.root["view:render"], self.root["label:text"]
        self.assertEqual([fn() for fn in saved], [1, 1])
        with defer_injections():
            remove()
            for fn in saved:
                with self.assertRaises(PermissionError):
                    fn()
        self.root.provide("source", lambda: 2)
        self.assertEqual(self.root["label:text"](), 2)
        self.assertEqual(self.root["view:render"](), 2)

    def test_manifest_bound_nested_service_inherits_optional_dependency(self):
        from drifox_zero.capabilities.injection import defer_injections

        registry = self.root.registry
        pool = registry.build_pool(
            plugin="panel", surface="default", host=None, declared={"service.root:source", "service.panel:text"}
        )
        panel = Context(pool=pool)
        self.addCleanup(panel.dispose)

        def mount(ctx):
            read = ctx.get("root:source")
            value = read() if read else "offline"
            ctx.plugin(lambda child: child.provide("text", lambda: value))

        panel.inject([], mount, optional="root:source")
        before = self.root["panel:text"]
        self.assertEqual(before(), "offline")
        # 服务注册已完成，延迟通知期间也不能继续交付旧的降级结果。
        with ExitStack() as cleanup:
            with registry.registration_batch(cleanup=cleanup) as batch:
                batch.register("service.root:source", lambda _: lambda: "online", surface="default")
            with self.assertRaises(PermissionError):
                before()
        self.assertEqual(self.root["panel:text"](), "online")
        with defer_injections():
            panel.dispose()
            self.assertIsNone(self.root.get("panel:text"))

    def test_reusing_and_editing_the_input_dict_still_detects_changes(self):
        calls = []

        def mount(ctx, cfg):
            ctx.accept(lambda new: calls.append(new["sizes"][0]), keys="sizes")

        config = {"sizes": [12]}
        fork = self.root.plugin(mount, config)
        config["sizes"][0] = 14
        fork.update(config)
        fork.update(config)
        config["sizes"][0] = 16
        fork.update(config)
        self.assertEqual(calls, [14, 16])

    def test_selective_updates_and_unhandled_mixed_change(self):
        log = []

        def mount(ctx, config):
            log.append("start")
            ctx.provide("read", lambda: 1)
            ctx.accept(lambda new: log.append(("layout", new.get("layout"))), keys=["layout", "margin"])
            ctx.accept(lambda new: log.append(("theme", new["dark"])), keys="dark")
            return lambda: log.append("stop")

        fork = self.root.plugin(mount, {"dark": False, "layout": [1]}, name="panel")
        read = self.root["panel:read"]
        fork.update({"layout": [1], "dark": False})
        self.assertEqual(log, ["start"])
        fork.update({"layout": [True], "dark": False})
        fork.update({"dark": True})
        self.assertEqual(log, ["start", ("layout", [True]), ("layout", None), ("theme", True)])
        self.assertEqual(read(), 1)
        fork.update({"dark": False, "connection": 2})
        self.assertEqual(log[-3:], [("theme", True), "stop", "start"])
        with self.assertRaises(PermissionError):
            read()

    def test_listener_hidden_during_trial_and_abandoned_when_parent_fails(self):
        calls = []

        def child(ctx):
            ctx.on("tick", lambda: calls.append("active"))
            cancel = ctx.once("tick", lambda: calls.append("cancelled"))
            cancel()

        def mount(ctx, fail):
            ctx.plugin(child)
            self.root.emit("tick")
            if fail:
                raise ValueError("aborted")

        with self.assertRaises(ValueError):
            self.root.plugin(mount, True)
        self.root.emit("tick")
        fork = self.root.plugin(mount, False)
        self.assertEqual(calls, [])
        self.root.emit("tick")
        fork.dispose()
        self.root.emit("tick")
        self.assertEqual(calls, ["active"])
        self.assertFalse(self.root.registry._listeners)

    def test_reentrant_update_and_disposal_from_accept(self):
        log = []

        def mount(ctx, cfg):
            def accept(config):
                with self.assertRaises(RuntimeError):
                    fork.update({"value": 3})
                fork.dispose()
                return False

            ctx.accept(accept, keys="value")
            log.append(cfg["value"])

        fork = self.root.plugin(mount, {"value": 1})
        fork.update({"value": 2})
        self.assertEqual(fork.status, "disposed")
        self.assertEqual(log, [1])

    def test_cleanup_can_dispose_the_fork_without_resurrecting_it(self):
        calls = []

        def mount(ctx, cfg):
            calls.append(cfg)
            ctx.on("tick", lambda: calls.append("tick"))
            return lambda: fork.dispose()

        fork = self.root.plugin(mount, 1)
        fork.update(2)
        self.root.emit("tick")
        self.assertEqual(fork.status, "disposed")
        self.assertEqual(calls, [1])

    def test_cancelled_acceptor_and_explicit_restart(self):
        calls = []

        def mount(ctx, cfg):
            calls.append(cfg["mode"])
            remove = ctx.accept(lambda _: calls.append("cancelled"), keys="mode")
            remove()
            ctx.accept(lambda _: False, keys="other")

        fork = self.root.plugin(mount, {"mode": 1})
        fork.update({"mode": 2})
        fork.update({"mode": 2, "other": 1})
        self.assertEqual(calls, [1, 2, 2])

    def test_waiting_fork_uses_latest_config_and_accepts_after_rebind(self):
        log = []

        def mount(ctx, cfg):
            log.append(cfg["n"])
            ctx.accept(lambda new: log.append(new["n"]), keys="n")

        fork = self.root.plugin(mount, {"n": 0}, inject="root:source")
        fork.update({"n": 1})
        stop = self.root.provide("source", lambda: 1)
        fork.update({"n": 2})
        stop()
        self.root.provide("source", lambda: 3)
        fork.update({"n": 4})
        self.assertEqual(log, [1, 2, 2, 4])
