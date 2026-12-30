"""只使用本地引擎源码和标准库，验证实际 CLI 边界。"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from drifox_zero.dev import check_plugin, create_service
from drifox_zero.distribution import primary_surface
from drifox_zero.project import ServiceProject


class DevelopmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def cli(self, *args, ok=True, stdin=None):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), DRIFOX_SERVICE_RUNTIMES="{}")
        result = subprocess.run(
            [sys.executable, "-S", "-m", "drifox_zero", *args],
            cwd=self.root,
            env=env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(result.returncode, 0 if ok else 1, (result.stdout, result.stderr))
        return result.stdout

    def test_composition_machine_output_types_and_cases(self):
        self.cli("init", "source", "--action", "read")
        self.cli("add", "transform", "--lang", "python")
        (self.root / "transform/services/__init__.py").write_bytes(
            b'def apply(ctx): ctx.provide("ping", lambda text: text.upper())\n'
        )
        self.cli("init", "report", "--use", "source:read", "--use", "transform:ping")
        report = json.loads(self.cli("inspect", "report", "--with-deps", "--json"))
        self.assertEqual(report["plugins"][-1]["uses"], ["service.source:read", "service.transform:ping"])
        types = self.cli("types", "report", "--with-deps")
        compile(types, "test_types.py", "exec")
        self.assertIn("service.report:run", self.cli("types", "report", "--lang", "typescript"))
        self.assertIn("--with-deps", self.cli("run", "report", "--json", ok=False))
        self.assertIn("--jsonl", self.cli("run", "report", "--node-bindings", "--json", ok=False))
        lines = self.cli("run", "report", "--jsonl", "--with-deps", stdin="[]\n[]\n")
        self.assertEqual([json.loads(line)["result"] for line in lines.splitlines()], ["PONG", "PONG"])
        case = self.root / "cases.json"
        options = ("test", "report", "--with-deps", "--strict", "--cases", "cases.json", "--json")
        case.write_bytes(b'[{"operation":"run","args":[],"expect":"PONG"}]')
        self.assertEqual(json.loads(self.cli(*options))["cases"], 1)
        case.write_bytes(b'[{"operation":"run","args":[],"expect":"hidden-value"}]')
        error = self.cli(*options, ok=False)
        self.assertNotIn("hidden-value", error)
        self.assertEqual(json.loads(error)["case"], 1)

    def test_static_operations_never_import_or_expose_custom_fields(self):
        self.cli("init", "demo")
        (self.root / "demo/services/__init__.py").write_bytes(
            b'from pathlib import Path\nPath("ran").touch()\ndef apply(ctx): pass\n'
        )
        file = self.root / "demo/.drifox-plugin/plugin.json"
        data = json.loads(file.read_bytes())
        data["config"] = {"private": "do-not-export"}
        file.write_bytes(json.dumps(data).encode())
        for action in ("check", "inspect", "types"):
            self.assertNotIn("do-not-export", self.cli(action, "demo"))
        self.assertFalse((self.root / "ran").exists())
        self.cli("init", "demo", ok=False)
        self.cli("init", "bad", "--use", "../source:read", ok=False)
        self.assertFalse((self.root / "bad").exists())

    def test_frontend_validation_and_cli_dispatch(self):
        self.cli("init", "backend")
        self.cli("init", "screen", "--template", "frontend", "--use", "backend:ping")
        run = ("run", "screen", "--with-deps", "--json")
        self.assertEqual(json.loads(self.cli(*run))["result"]["entry"], "index.html")
        self.assertEqual(json.loads(self.cli(*run, "--args", '["@call"]'))["result"], "pong")
        content = json.loads(self.cli(*run, "--args", '["@asset","style.css"]'))["result"]
        self.assertEqual(base64.b64decode(content["base64"]), (self.root / "screen/frontend/style.css").read_bytes())
        self.cli(*run, "--args", '["@asset","../services/__init__.py"]', ok=False)
        spec = self.root / "screen/.drifox-plugin/plugin.json"
        for name in ("../secret.js", "not-listed.js", "/tmp/file.js", "style.css"):
            data = json.loads(spec.read_bytes())
            data["frontend"]["files"][-1] = name
            spec.write_bytes(json.dumps(data).encode())
            self.assertFalse(check_plugin(self.root / "screen")["ok"])


class FrontendLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_asset_only_change_reload_failure_recovery_and_revocation(self):
        with tempfile.TemporaryDirectory() as folder:
            screen = Path(folder) / "screen"
            create_service(screen, "frontend")
            css = screen / "frontend/style.css"
            async with ServiceProject(screen, surface=primary_surface()) as project:
                request = project.bind("request")
                first = request()
                self.assertEqual(first, await project.call("request"))
                with self.assertRaises(ValueError):
                    project.bind("other:request")
                css.unlink()
                with self.assertRaises(OSError):
                    await project.reload()
                self.assertEqual(first, await project.call("request"))
                css.write_bytes(b"body{color:salmon}")
                self.assertEqual(await project.reload(), ("screen",))
                with self.assertRaises(PermissionError):
                    request()
                self.assertNotEqual(first, await project.call("request"))
                self.assertEqual(await project.reload(), ())
                request = project.bind("request")
            with self.assertRaises(PermissionError):
                request()
