"""移除模块导入时按 Python 的真实名字解析规则检查整份候选源码。"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from drifox_zero.loaders import live_source


class ImportRemovalTests(unittest.TestCase):
    def analyze(self, body, header=""):
        return live_source._analyze(
            Path("panel.py"),
            "plugins.sample.panel",
            b"",
            (header + body).encode(),
            (header + "import math\n" + body).encode(),
        )

    def test_module_reads_survive_local_shadowing_in_other_scopes(self):
        for body in (
            "def f():\n    def inner(): import math\n    return math.pi",
            "def f():\n    class Inner: math = 0\n    return math.pi",
            "def f(): return (lambda n=math.pi: n)()",
            "def f(math):\n    def inner():\n        global math\n        return math.pi\n    return inner()",
            "def f(): return [x for x in math.values()]",
            "def f(n: math.pi): pass",
            "type T = math.pi",
        ):
            with self.subTest(body=body):
                self.assertEqual(self.analyze(body).rejection_detail, "import_in_use")

    def test_annotations_remain_resolvable_with_postponed_evaluation(self):
        for body in ("def f(n: math.pi): pass", "def f() -> math.pi: pass", "n: math.pi = 3"):
            with self.subTest(body=body):
                result = self.analyze(body, "from __future__ import annotations\n")
                self.assertEqual((result.rejection_detail, result.rejection_line), ("import_in_use", 2))

    def test_local_bindings_do_not_prevent_import_removal(self):
        for body in (
            "def f(math): return math.pi",
            "def f(): return [math for math in ()]",
            "def f():\n    import math\n    return lambda: math.pi",
            "def f():\n    match 1:\n        case {'value': math}: return math",
        ):
            with self.subTest(body=body):
                self.assertFalse(self.analyze(body).rejection)

    def test_bulk_removal_keeps_last_generation_callable_on_failure(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = root / "panel.py"
        body = "def read():\n    def inner(): import math\n    return math.pi\n"
        source = "import os, sys, math\n" + body
        module = ModuleType(f"plugins.{root.name}.panel")
        module.__file__ = str(path)
        exec(compile(source, str(path), "exec"), vars(module))
        saved = module.read
        expected = saved()
        self.enterContext(patch.dict(sys.modules, {module.__name__: module}))
        for key in ("_prepared", "_receipts", "_sources", "_retry"):
            self.enterContext(patch.object(live_source, key, {}))
        self.enterContext(patch.object(live_source, "trusted_path", return_value=True))
        info = {"system_services": {}, "reload_paths": {"panel.py": ["services"]}}
        self.enterContext(patch.object(live_source, "bundled", return_value={root.name: info}))
        path.write_bytes(source.encode())
        live_source.track(root.name, root)
        path.write_bytes(body.encode())
        live_source.prepare_changes(root.name, root, [path])
        with self.assertRaisesRegex(ValueError, "math"):
            live_source.refresh(root.name, root, [path])
        self.assertEqual(saved(), expected)
        self.assertIs(module.sys, sys)
        path.write_bytes(("import math\n" + body).encode())
        self.assertTrue(live_source.refresh(root.name, root, [path]))
        self.assertEqual(saved(), expected)
        self.assertNotIn("os", vars(module))
        self.assertNotIn("sys", vars(module))
