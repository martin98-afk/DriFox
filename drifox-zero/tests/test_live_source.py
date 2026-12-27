"""只使用标准库测试运行中更新。测试目录与真实分发根隔离。"""

import importlib.util
import os
import py_compile
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from drifox_zero import distribution
from drifox_zero.loaders import live_source

SOURCE = """\
CAPTION = "a"
cache = []
class View:
    def __init__(self):
        cache.append("created")
        self.raw = 1

    @property
    def number(self):
        return self.raw + 1

    @number.setter
    def number(self, value):
        self.raw = value + 1

    @classmethod
    def name(cls):
        return cls.__name__ + "!"

    @staticmethod
    def scale(n=1, *, k=2):
        return n*k

    def label(self):
        return CAPTION + str(self.number)
"""


class SourceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = root / "plugins" / "example"
        self.entry = self.make_file("services/__init__.py", "")
        self.make_file(".drifox-plugin/plugin.json", '{"name":"example","system_services":{}}')
        self.path = self.make_file("view.py", SOURCE)
        self.extra = self.make_file("other.py", "size = 1\n")
        self.enterContext(patch.object(distribution, "_root", root))
        self.info = {"reload_paths": {"view.py": "services", "other.py": "services"}, "system_services": {}}
        self.enterContext(patch.object(live_source, "bundled", return_value={"example": self.info}))
        self.enterContext(patch.object(live_source, "_sources", {}))
        self.enterContext(patch.object(live_source, "_retry", {}))
        self.view = self.load(self.path)
        self.extra_module = self.load(self.extra)
        live_source.track("example", self.directory)
        self.reloads = []

    def make_file(self, name, text):
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def load(self, path):
        name = f"plugins.example.{path.stem}"
        module = types.ModuleType(name)
        module.__file__ = str(path)
        self.enterContext(patch.dict(sys.modules, {name: module}))
        exec(compile(path.read_bytes(), str(path), "exec", dont_inherit=True), vars(module))
        return module

    def refresh(self, *files, accepted=True):
        def reload():
            self.reloads.append("entry")
            return accepted

        return live_source.refresh("example", self.directory, files, reload)

    def test_save_before_watcher_is_detected_and_does_not_leave_same_second_bytecode(self):
        live_source.clear()
        self.info["system_services"]["refresh"] = "sync"
        live_source.track_sources(refresh_only=True)
        old = self.path.stat()
        py_compile.compile(str(self.path), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        view = self.view.View()
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.path.stat().st_size, old.st_size)
        live_source.track_sources()
        self.assertEqual(live_source.missed_changes(), {self.path})
        with patch("drifox_zero.application._resolve", return_value=lambda changes, undo: None):
            self.assertTrue(self.refresh(*live_source.missed_changes()))
        self.assertEqual(live_source.missed_changes(), set())
        self.assertEqual(view.label(), "b2")
        # 模拟重启后的普通导入，必须读取新内容。
        spec = importlib.util.spec_from_file_location("fresh", self.path)
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        self.assertEqual(fresh.View().label(), "b2")

    def test_late_worker_cannot_restore_sources_after_unload(self):
        epoch = live_source._epoch
        live_source.clear()
        live_source.track("example", self.directory, epoch=epoch)
        self.assertEqual(live_source._sources, {})
        live_source.track_sources(refresh_only=True)
        self.assertEqual(live_source._sources, {})
        live_source.track_sources()
        self.assertIn(self.path, live_source._sources)

    def test_existing_instances_and_slots_keep_their_identity(self):
        old = self.view.View
        v = old()
        label = v.label
        scale = v.scale
        getter, setter = old.number.fget, old.number.fset
        self.make_file(
            "view.py",
            SOURCE.replace('"a"', '"b"')
            .replace("return self.raw + 1", "return self.raw + 3")
            .replace("value + 1", "value + 2")
            .replace('"!"', '"?"')
            .replace("n=1, *, k=2", "n=5, *, k=6")
            .replace("return CAPTION", 'return "-" + CAPTION')
            .replace('cache.append("created")', 'raise AssertionError("constructor reentered")'),
        )
        self.assertTrue(self.refresh(self.path))
        self.assertIs(self.view.View, old)
        self.assertIs(v.label.__func__, label.__func__)
        self.assertIs(scale, old.scale)
        self.assertIs(old.number.fget, getter)
        self.assertIs(old.number.fset, setter)
        self.assertEqual(self.view.cache, ["created"])
        self.assertEqual(v.name(), "View?")
        self.assertEqual(scale(), 30)
        v.number = 4
        self.assertEqual(label(), "-b9")
        self.assertEqual(self.reloads, [])

    def test_live_link(self):
        from drifox_zero.application import link

        self.view.link = link
        self.make_file("view.py", SOURCE + '\ninspect_plugins = link("service.example:inspect")\n')
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.inspect_plugins._name, "example")
        self.assertEqual(self.view.inspect_plugins._cid, "service.example:inspect")
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(self.view, "inspect_plugins"))

    def test_manual_retry_republishes_even_with_pending_sources(self):
        live_source.clear()
        live_source.track("example", self.directory)
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh())
        self.assertEqual(self.reloads, ["entry"])

    def test_immutable_declarations_and_rejection_location(self):
        import re

        self.view.re = re
        updated = SOURCE + 'EVENTS = frozenset({"start", "stop"})\nPATTERN = re.compile("a.b", re.DOTALL)\n'
        self.make_file("view.py", updated)
        self.assertTrue(self.refresh(self.path))
        self.assertIsInstance(self.view.EVENTS, frozenset)
        self.assertTrue(self.view.PATTERN.match("a\nb"))
        self.make_file("view.py", updated + 'BAD = cache.clear()\n')
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        result = live_source.reload_status("example")
        self.assertEqual(result["file"], "view.py")
        self.assertEqual(result["line"], len(updated.splitlines()) + 1)
        self.assertEqual(result["symbol"], "BAD")
        self.assertEqual(result["reason"], "unsupported_initializer")
        self.assertNotIn("cache.clear", str(result))
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertNotIn("file", live_source.reload_status("example"))

    def test_fake_event_and_shadowed_factories_are_never_called(self):
        calls = []
        self.view.dispatch = types.SimpleNamespace(Event=lambda: calls.append(1))
        self.view.frozenset = lambda x: calls.append(2)
        self.view.re = types.SimpleNamespace(compile=lambda x: calls.append(3))
        for declaration in ('    signal = dispatch.Event()', 'X = frozenset({1})', 'X = re.compile("abc")'):
            self.make_file("view.py", SOURCE + declaration + "\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path)
        self.assertFalse(calls)

    def test_reload_receipt(self):
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.entry, accepted=False))
        record = live_source.reload_status("example")
        self.assertEqual(record["stage"], "services")
        self.assertEqual(record["state"], "retained")
        self.assertTrue(self.refresh(self.entry))
        self.assertEqual(live_source.reload_status("example")["state"], "committed")
        self.make_file("view.py", "private_secret = \n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path)
        record = live_source.reload_status("example")
        self.assertEqual(record["error_type"], "SyntaxError")
        self.assertNotIn("private_secret", str(record))

    def test_batch_is_retried_on_single_file_fix(self):
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "size =\n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path, self.extra)
        self.assertEqual(self.view.CAPTION, "a")
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(self.view.CAPTION, "b")
        self.assertEqual(self.extra_module.size, 2)
        self.assertFalse(live_source._retry)

    def test_failed_registration_rolls_back_functions_and_declarations(self):
        old = self.view.View.scale
        code = old.__code__
        self.make_file("view.py", SOURCE.replace("n=1", "n=7").replace('"a"', '"b"'))
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertIs(old.__code__, code)
        self.assertEqual(old(), 2)
        self.assertEqual(self.view.CAPTION, "a")
        self.assertTrue(self.refresh(self.entry))
        self.assertEqual(old(), 14)
        self.assertEqual(self.reloads, ["entry", "entry"])

    def test_failed_refresh_runs_plugin_undo_before_restoring_definitions(self):
        seen = []

        def callback(changes, undo):
            self.assertEqual(changes[0].name, "CAPTION")
            undo.callback(lambda: seen.append(self.view.CAPTION))
            raise RuntimeError("failed on current object")

        self.info["system_services"]["refresh"] = "sync"
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with patch("drifox_zero.application._resolve", return_value=callback) as resolve:
            with self.assertRaisesRegex(RuntimeError, "current object"):
                self.refresh(self.path)
            resolve.assert_called_once_with("service.example:sync")
        self.assertEqual(seen, ["b"])
        self.assertEqual(self.view.CAPTION, "a")

    def test_retirement_only_runs_after_the_entire_batch_commits(self):
        seen = []

        def callback(changes, undo):
            undo.callback(seen.append, "rollback")
            undo.after_commit(seen.append, "retire")

        self.info["system_services"]["refresh"] = "sync"
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("services/__init__.py", "pass\n")
        with patch("drifox_zero.application._resolve", return_value=callback):
            self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
            self.assertEqual(seen, ["rollback"])
            self.assertTrue(self.refresh(self.entry))
        self.assertEqual(seen, ["rollback", "retire"])

    def test_add_and_revert_preloaded_imports_with_rollback(self):
        changed = "from sys import version as existing\n" + SOURCE.replace(
            "return CAPTION", "return existing + CAPTION"
        )
        old = self.view.View()
        self.make_file("view.py", changed)
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertFalse(hasattr(self.view, "existing"))
        self.assertEqual(old.label(), "a2")
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(old.label(), sys.version + "a2")
        self.make_file("view.py", SOURCE)
        self.make_file("services/__init__.py", "# revised\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertEqual(old.label(), sys.version + "a2")
        self.assertTrue(self.refresh(self.entry))
        self.assertEqual(old.label(), "a2")
        self.assertFalse(hasattr(self.view, "existing"))

    def test_reverting_added_helpers_is_transactional(self):
        view = self.view.View()
        changed = (
            'TAG = "OK"\n'
            + SOURCE
            + '\n    PREFIX = "v1"\n    def message(self):\n        return self.PREFIX + TAG + self.label()\n'
            + "\ndef describe(view):\n    return view.message()\n"
        )
        self.make_file("view.py", changed)
        self.assertTrue(self.refresh(self.path))
        bound = view.message
        self.assertEqual(self.view.describe(view), "v1OKa2")
        self.make_file("view.py", changed.replace("v1", "v2").replace("OK", "!"))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(bound(), "v2!a2")
        self.make_file("view.py", SOURCE)
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertIs(view.message.__func__, bound.__func__)
        self.assertEqual(self.view.describe(view), "v2!a2")
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(view, "message") or hasattr(view, "PREFIX"))
        self.assertFalse(hasattr(self.view, "TAG") or hasattr(self.view, "describe"))
        self.assertEqual(view.label(), "a2")

    def test_never_overwrite_an_existing_binding_or_remove_a_runtime_replacement(self):
        self.view.existing = "original"
        self.make_file("view.py", SOURCE + '\nexisting = "changed"\n')
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(self.view.existing, "original")
        self.make_file("view.py", SOURCE + '\ndef message(): return "one"\n')
        self.assertTrue(self.refresh(self.path))
        self.view.message = lambda: "preserved"
        self.make_file("view.py", SOURCE)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(self.view.message(), "preserved")

    def test_import_edits_never_run_loaders_or_foreign_exports(self):
        stranger = types.ModuleType("plugins.elsewhere")
        stranger.visible = 1
        calls = []
        stranger.__getattr__ = lambda name: calls.append(name)
        self.enterContext(patch.dict(sys.modules, {"plugins.elsewhere": stranger, "not_ready": stranger}))
        for line in (
            "from plugins.elsewhere import visible",
            "from not_ready import delayed",
            "from not_loaded_here import item",
            "from sys import version as CAPTION",
            "from sys import *",
        ):
            self.make_file("view.py", line + "\n" + SOURCE)
            with self.assertRaises(ValueError):
                self.refresh(self.path)
        self.assertEqual(calls, [])
        self.assertEqual(self.view.CAPTION, "a")

    def test_docstrings_do_not_block_method_updates_and_roll_back_together(self):
        instance = self.view.View()
        changed = '"module doc"\n' + SOURCE.replace("class View:", 'class View:\n    "new doc"').replace(
            "return CAPTION", 'return "changed"'
        )
        self.make_file("view.py", changed)
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertIsNone(self.view.__doc__)
        self.assertIsNone(instance.__doc__)
        self.assertEqual(instance.label(), "a2")
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.__doc__, "module doc")
        self.assertEqual(instance.__doc__, "new doc")
        self.assertEqual(instance.label(), "changed2")
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertIsNone(instance.__doc__)
        self.assertIsNone(self.view.__doc__)

    def test_original_import_can_move_to_preloaded_module_but_not_lose_a_runtime_binding(self):
        # 模拟已经启动的插件在同一模块内改用 module.name。
        old = 'from sys import version as existing\n' + SOURCE.replace('return CAPTION', 'return existing + CAPTION')
        self.make_file("view.py", old)
        live_source.clear()
        live_source.track("example", self.directory)
        module = self.load(self.path)
        instance = module.View()
        self.make_file("view.py", old.split("\n", 1)[1])
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.make_file("view.py", SOURCE)
        saved = module.existing
        module.existing = "overridden"
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(instance.label(), "overriddena2")
        module.existing = saved
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertEqual(instance.label(), sys.version + "a2")
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(module, "existing"))
        self.assertEqual(instance.label(), "a2")

    def test_appending_optional_keyword_preserves_existing_slots(self):
        slot = self.view.View.scale
        update = SOURCE.replace("*, k=2", "*, k=2, offset=0").replace("return n*k", "return n*k + offset")
        for incompatible in ("*, k=2, offset", "*, renamed=2, offset=0", "extra=0, *, k=2"):
            self.make_file("view.py", SOURCE.replace("*, k=2", incompatible))
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertEqual(slot(3), 6)
        self.make_file("view.py", update)
        self.assertTrue(self.refresh(self.path))
        self.assertIs(slot, self.view.View.scale)
        self.assertEqual(slot(3), 6)
        self.assertEqual(slot(3, offset=1), 7)

    def test_incompatible_updates_never_reset_state_or_execute_module(self):
        view = self.view.View()
        for source in (
            "import time\n" + SOURCE,
            "cache.clear()\n" + SOURCE,
            SOURCE.replace("class View:", "class View(list):"),
            SOURCE.replace("cache = []", "cache = [1]"),
            SOURCE.replace("def label(self):", "def label(self, required):"),
            SOURCE.replace("def label(self):", "async def label(self):"),
            SOURCE.replace("return CAPTION", "return super().label() + CAPTION"),
            SOURCE.replace("    @staticmethod\n", ""),
            SOURCE.replace('CAPTION = "a"\n', ""),
            SOURCE.replace("n=1, *, k=2", "n, *, k=2"),
            SOURCE.replace("n=1, *, k=2", "n=1, *, k"),
        ):
            with self.subTest(source=source):
                self.make_file("view.py", source)
                with self.assertRaises(ValueError):
                    self.refresh(self.path)
                self.assertEqual(view.label(), "a2")
                self.assertEqual(self.view.cache, ["created"])

    def test_rejects_another_plugins_file_and_redirected_module(self):
        other = self.make_file("../second/view.py", "flag = False\n")
        with self.assertRaises(PermissionError):
            self.refresh(other)
        self.view.__file__ = str(other)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with self.assertRaises(ImportError):
            self.refresh(self.path)
        self.assertEqual(self.view.CAPTION, "a")

    def test_frozen_distribution_with_sources_remains_editable(self):
        with patch.object(sys, "frozen", True, create=True):
            live_source.clear()
            live_source.track_sources()
            self.make_file("view.py", SOURCE.replace('"a"', '"z"'))
            self.assertTrue(self.refresh(self.path))
            self.assertEqual(self.view.CAPTION, "z")
