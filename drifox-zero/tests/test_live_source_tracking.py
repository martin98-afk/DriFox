"""随包插件的监听基线只增补新文件，同一轮共用临时存储。"""

import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from drifox_zero import distribution
from drifox_zero.loaders import _reload_groups, _source_snapshot, live_source


class SourceTrackingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(distribution, "_root", self.root))
        self.enterContext(patch.object(sys, "meta_path", sys.meta_path.copy()))
        self.enterContext(patch.object(live_source, "_sources", {}))
        self.info = {}
        self.enterContext(patch.object(live_source, "bundled", return_value=self.info))

    def plugin(self, name):
        self.info[name] = {"system_services": {}, "reload_paths": {"ui": ["services"]}}
        directory = self.root / "plugins" / name
        for item in (".drifox-plugin/plugin.json", "services/__init__.py", "ui/nested/view.py"):
            path = directory / item
            path.parent.mkdir(parents=True)
            path.write_bytes(b"")
        return directory / "ui/nested/view.py"

    def test_scoped_storage_and_second_scan(self):
        rng = random.Random(12)
        paths = [self.plugin(name) for name in ("first", "second")]
        for path in paths:
            path.write_bytes(b"# " + rng.randbytes(8192).hex().encode())
        with patch.object(_source_snapshot, "TemporaryFile", wraps=tempfile.TemporaryFile) as create:
            live_source.track_sources()
        self.assertEqual(create.call_count, 1)
        self.assertEqual(live_source.missed_changes(), set())
        paths[0].write_bytes(b"# changed")
        added = paths[1].with_name("new.py")
        added.write_bytes(b"n = 1")
        with patch.object(live_source, "_read_source", wraps=live_source._read_source) as read:
            live_source.track_sources()
        self.assertEqual([call.args[0] for call in read.call_args_list], [added])
        self.assertEqual(live_source.missed_changes(), {paths[0]})

    def test_deletion_after_group_validation_defers_only_the_changed_group(self):
        path = self.plugin("sample")
        folder = self.root / "plugins/sample"
        first = path.with_name("first.py")
        first.write_bytes(b"")
        self.info["sample"]["reload_groups"] = {"first": ["ui/nested/first.py"], "view": ["ui/nested/view.py"]}
        live_source.track_sources()
        first.write_bytes(b"x = 1")
        path.write_bytes(b"x = 2")
        partition = _reload_groups.partition

        def remove_after_validation(*args, **kwargs):
            result = partition(*args, **kwargs)
            path.unlink()
            return result

        for key in ("_prepared", "_receipts", "_retry"):
            self.enterContext(patch.object(live_source, key, {}))
        with patch.object(_reload_groups, "partition", remove_after_validation):
            with self.assertRaisesRegex(RuntimeError, "再次改变"):
                live_source.refresh("sample", folder, [first, path])
        self.assertEqual(live_source._retry[folder], {path})
        self.assertEqual(live_source.missed_changes(), {path})
        self.assertTrue(live_source.refresh("sample", folder, [path]))
        self.assertFalse(live_source._retry)

    def test_only_real_files_under_the_plugin_are_tracked(self):
        path = self.plugin("sample")
        outside = self.root / "other"
        outside.mkdir()
        (outside / "external.py").write_bytes(b"")
        self.info["sample"]["reload_paths"]["../../other"] = ["services"]
        try:
            path.with_name("link.py").symlink_to(path)
            path.with_name("alias").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("当前平台无法创建链接")
        live_source.track_sources()
        self.assertEqual(set(live_source._sources), {path, self.root / "plugins/sample/services/__init__.py"})
