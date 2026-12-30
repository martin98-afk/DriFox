"""独立引擎发现跨语言服务时，不要求创建 Python 占位文件。"""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from drifox_zero import PluginManager
from drifox_zero.testing import PluginTestRuntime


class StdioDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.manager = PluginManager(self.root)
        self.addCleanup(self.manager.close)
        self.entry = self.root / "sample/services/main.mjs"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_bytes(b"export const value = 1")
        self.manifest = self.root / "sample/.drifox-plugin/plugin.json"
        self.manifest.parent.mkdir()
        self.spec = {
            "name": "sample",
            "components": {"services": True},
            "capabilities": ["service.sample:ping"],
            "service_process": {"actions": ["ping"], "stdio": {"runtime": "node", "entry": "main.mjs"}},
        }
        self.manifest.write_bytes(json.dumps(self.spec).encode())

    def test_scan_and_targeted_updates_track_all_assets_without_python(self):
        # 仅验证发现和版本。禁用后不需要在本机安装运行时。
        self.manager.unload("sample")
        self.manager.start()
        self.assertIsNotNone(self.manager.get_plugin("sample"))
        self.assertEqual(self.manager.reload_changed("sample"), ())
        before = self.entry.stat()
        self.entry.write_bytes(b"export const value = 2")
        os.utime(self.entry, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.manager.reload_changed("sample"), ("sample",))
        self.entry.with_name("data.bin").write_bytes(b"abc")
        self.assertEqual(self.manager.reload_changed("sample"), ("sample",))
        self.entry.unlink()
        self.assertEqual(self.manager.reload_changed("sample"), ("sample",))
        self.assertIsNotNone(self.manager.get_plugin("sample"))
        self.entry.parent.rename(self.root / "quarantine")
        self.manager.start()
        self.assertIsNotNone(self.manager.get_plugin("sample"))
        self.manifest.unlink()
        self.manager.start()
        self.assertIsNone(self.manager.get_plugin("sample"))

    def test_service_files_do_not_follow_hard_links(self):
        outside = self.root / "outside"
        outside.write_bytes(b"other")
        self.entry.unlink()
        try:
            self.entry.hardlink_to(outside)
        except OSError:
            self.skipTest("当前文件系统不支持硬链接")
        with self.assertRaises(PermissionError):
            self.manager._scan()

    def test_runtime_accepts_only_explicit_stdio_dependencies_without_python(self):
        target = self.root / "client"
        target.mkdir()
        dependency = self.root / "sample"
        runtime = PluginTestRuntime(target, dependencies=[dependency])
        self.addCleanup(runtime.close)
        self.assertEqual(runtime.dependencies, ["sample"])
        for process in ({"service_process": {"actions": ["ping"]}}, {}):
            with self.subTest(process=process):
                self.manifest.write_bytes(json.dumps({"name": "sample", **process}).encode())
                self.assertEqual(self.manager._scan(), {})
                with self.assertRaises(ValueError):
                    PluginTestRuntime(target, dependencies=[dependency])
