"""跨线程复用已确认的边界，动态导入始终保持整批事务。"""

import unittest
from unittest.mock import patch

from drifox_zero.loaders import _reload_groups as groups


class TestReloadImports(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(groups, "_dependencies", {}))

    def test_dynamic_import_still_blocks_partition_on_cache_hit(self):
        package = "plugins.sample.widgets"
        source = b"from importlib import import_module"
        with self.assertRaises(ValueError):
            groups._targets(source, package)
        with patch.object(groups, "_imports", side_effect=AssertionError("不应再次遍历")):
            with self.assertRaises(ValueError):
                groups._targets(source, package)
        self.assertEqual(groups._targets(b"from . import a", package), {package, package + ".a"})

    def test_long_repeated_prefix_is_not_charged_per_dependency(self):
        package = "plugins.long_package_for_reload.widgets"
        source = ("from . import " + ", ".join(f"widget_{i}" for i in range(220))).encode()
        names = groups._targets(source, package)
        self.assertEqual(len(names), 221)
        with patch.object(groups, "_imports", side_effect=AssertionError("不应再次遍历")):
            self.assertEqual(groups._targets(source, package), names)
        self.assertIn("plugins.other.widget_1", groups._targets(source, "plugins.other"))

    def test_unresolved_results_share_the_same_capacity(self):
        for i in range(140):
            with self.assertRaises(ValueError):
                groups._targets(f"exec({i})".encode(), "plugins.example")
        self.assertEqual(len(groups._dependencies), 128)
