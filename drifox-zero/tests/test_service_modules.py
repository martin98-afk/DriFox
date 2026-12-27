"""服务私有包的换代、撤销、延迟导入和路径边界。"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from drifox_zero import PluginManager
from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.loaders.service_loader import _Packages


class ServiceModuleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.plugin = self.root / "store"
        self.services = self.plugin / "services"
        self.entry = self.services / "__init__.py"
        self.services.mkdir(parents=True)
        manifest = self.plugin / ".drifox-plugin/plugin.json"
        manifest.parent.mkdir()
        manifest.write_bytes(b'{"name":"store","capabilities":["service.store:read"]}')
        self.manager = PluginManager(self.root)
        self.addCleanup(self.manager.close)
        self.entry.write_bytes(
            b"def read():\n    from .data.value import value\n    return value\n"
            b"def apply(ctx): ctx.provide('read', read)\n"
        )

    def test_retirement_only_touches_own_namespace_including_late_imports(self):
        child = self.services / "data/value.py"
        child.parent.mkdir()
        child.write_bytes(b"value = 7")
        ctx = self.manager.start()
        key = f"_drifox_services_{ctx.registry._service_scopes['store'].generation}"
        self.assertNotIn(key + ".data", sys.modules)
        self.assertEqual(ctx["store:read"](), 7)
        self.assertIn(key + ".data.value", sys.modules)
        peer = key + "0.data"
        sys.modules[peer] = object()
        self.addCleanup(sys.modules.pop, peer, None)
        child.write_bytes(b"value = 9")
        self.manager.reload("store")
        self.assertIn(peer, sys.modules)
        for suffix in ("", ".data", ".data.value"):
            self.assertNotIn(key + suffix, sys.modules)
        self.assertNotIn(key, _Packages.loaded)
        self.assertEqual(ctx["store:read"](), 9)
        self.manager.close()

    def test_session_keeps_direct_service_and_unload_revokes_all_versions(self):
        from drifox_zero import turns

        def source(number):
            self.entry.write_bytes(
                f"def read(): return {number}\ndef apply(ctx): ctx.provide('read', read)\n".encode()
            )

        source(1)
        ctx = self.manager.start()
        old = turns.Version()
        source(2)
        self.manager.reload("store")
        middle = turns.Version()
        source(3)
        self.manager.reload("store")
        read = ctx["store:read"]
        self.assertEqual([old.run(read), middle.run(read), read()], [1, 2, 3])
        self.manager.unload("store")
        with self.assertRaises(PermissionError):
            old.run(read)
        self.manager.enable("store")
        self.assertEqual(old.run(ctx["store:read"]), 3)

    def test_failed_registration_drops_new_children_only(self):
        data = self.services / "data"
        data.mkdir()
        (data / "value.py").write_bytes(b"value = 1")
        ctx = self.manager.start()
        read = ctx["store:read"]
        self.assertEqual(read(), 1)
        before = set(_Packages.loaded)
        modules = {name for name in sys.modules if name.startswith("_drifox_services_")}
        self.entry.write_bytes(b"from .data.value import value\nraise ValueError('bad')\n")
        with self.assertRaises(ValueError):
            self.manager.reload("store")
        self.assertEqual(set(_Packages.loaded), before)
        self.assertEqual({name for name in sys.modules if name.startswith("_drifox_services_")}, modules)
        self.assertEqual(read(), 1)

    def test_scope_retired_before_stage_does_not_leave_private_package(self):
        scope = PluginScope("store", "services")
        key = f"_drifox_services_{scope.generation}"
        scope.close()
        installed = _Packages in sys.meta_path
        with self.assertRaises(RuntimeError):
            _Packages.stage(SimpleNamespace(path=self.plugin, manifest={}), scope)
        self.assertEqual(_Packages in sys.meta_path, installed)
        self.assertNotIn(key, _Packages.loaded)
        self.assertNotIn(key, sys.modules)

    def test_declared_encoding_is_shared_by_the_guard_and_the_compiler(self):
        self.entry.write_bytes(
            "# coding: latin-1\ndef apply(ctx): ctx.provide('read', lambda: 'café')\n".encode("latin-1")
        )
        self.assertEqual(self.manager.start()["store:read"](), "café")

    def test_namespace_package_cannot_redirect_outside_services(self):
        outside = self.root / "external"
        outside.mkdir()
        try:
            (self.services / "data").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.entry.write_bytes(b"from . import data\ndef apply(ctx): pass\n")
        with self.assertRaisesRegex(ImportError, "超出插件目录"):
            self.manager.start()
