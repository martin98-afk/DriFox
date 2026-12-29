"""从真实插件图协商 Node 纯函数，拒绝无声明、无注入和已注销的服务。"""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from drifox_zero.dev import check_plugin, create_service
from drifox_zero.node import BRIDGE, announce, local_action
from drifox_zero.testing import PluginTestRuntime

_NODE = shutil.which("node")


class NodeBindingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.leaf = self.root / "math"
        self.entry = self.root / "client"
        create_service(self.leaf, "node", action="double")
        self.module = self.leaf / "services/actions.mjs"
        self.module.write_bytes(b"export function double(n) { return 2*n }\n")
        create_service(self.entry, use=["math:double"])
        self.dispatch = self.entry / "services/__init__.py"
        self.dispatch.write_bytes(
            b"from drifox_zero.node import local_action\n"
            b'inject = ["service.math:double"]\n'
            b"def apply(ctx):\n"
            b"    double = ctx[inject[0]]\n"
            b'    @local_action("compute", inject[0])\n'
            b"    async def run(op, payload): return await double(payload)\n"
            b'    ctx.provide("run", run)\n'
        )
        self.file = self.leaf / ".drifox-plugin/plugin.json"
        self.manifest = json.loads(self.file.read_bytes())

    def modules(self, value):
        self.file.write_bytes(json.dumps({**self.manifest, "node_local": value}).encode())

    def runtime(self):
        return PluginTestRuntime(self.entry, dependencies=[self.leaf], runtimes={("math", "node"): _NODE})

    def test_validate_bindings(self):
        self.assertTrue(BRIDGE.is_file())
        for invalid in [[], {}, {"other": "actions.mjs"}, {"double": "../actions.mjs"}, {"double": "main.py"}]:
            self.modules(invalid)
            self.assertFalse(check_plugin(self.leaf)["ok"])
        self.modules({"double": "actions.mjs"})
        self.assertTrue(check_plugin(self.leaf)["ok"])
        with self.assertRaises(ValueError):
            local_action("@asset", "service.math:double")

    @unittest.skipUnless(_NODE, "需要 Node")
    def test_snapshot_and_dispose(self):
        self.modules({"double": "actions.mjs"})
        expected = hashlib.sha256(self.module.read_bytes()).hexdigest()
        output = io.StringIO()
        with self.runtime() as runtime:
            self.module.write_bytes(b"export function double(n) { return 3*n }\n")
            announce(runtime, "service.client:run", output)
            self.assertEqual(
                json.loads(output.getvalue()),
                {
                    "zero": "bindings",
                    "routes": [
                        {
                            "operation": "compute",
                            "chain": ["service.client:run", "service.math:double"],
                            "file": "actions.mjs",
                            "outcome": False,
                            "sha256": expected,
                        }
                    ],
                },
            )
        self.assertEqual([json.loads(line)["zero"] for line in output.getvalue().splitlines()], ["bindings", "revoke"])

    @unittest.skipUnless(_NODE, "需要 Node")
    def test_no_delegation_without_both_opt_ins_and_actual_dependency(self):
        def routes():
            output = io.StringIO()
            with self.runtime() as runtime:
                announce(runtime, "service.client:run", output)
                return json.loads(output.getvalue())["routes"]

        self.assertEqual(routes(), [])
        self.modules({"double": "actions.mjs"})
        original = self.dispatch.read_bytes()
        self.dispatch.write_bytes(original.replace(b'    @local_action("compute", inject[0])\n', b""))
        self.assertEqual(routes(), [])
        self.dispatch.write_bytes(
            original.replace(b"inject = [", b"keys = [")
            .replace(b"double = ctx[inject[0]]", b"double = None")
            .replace(b"inject[0]", b"keys[0]")
        )
        self.assertEqual(routes(), [])
