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
        # 第一次导入 application 可能触发分发目录缓存。不能把测试目录留给后续的宿主测试。
        if distribution._root is not None:
            distribution.bundled()
        self.enterContext(patch.object(distribution, "_root", root))
        self.enterContext(patch.object(live_source, "_prepared", {}))
        self.enterContext(patch.object(live_source, "_receipts", {}))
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

    def test_view_only_transaction_checks_version_reentry_and_epoch(self):
        self.info["system_services"]["refresh"] = "update"
        history = []
        with self.assertRaises(ValueError), live_source.view_transaction("example", 1):
            self.fail("不能重建过期视图")
        with live_source.view_transaction("example", 0) as transaction:
            transaction.callback(history.append, "rollback")
            transaction.after_commit(history.append, "commit")
            with self.assertRaises(RuntimeError):
                self.refresh(self.path)
        self.assertEqual(history, ["commit"])
        with self.assertRaises(RuntimeError), live_source.view_transaction("example", 0) as transaction:
            transaction.callback(history.append, "rollback")
            live_source.clear()
        self.assertEqual(history, ["commit", "rollback"])
        self.assertFalse(self.reloads)

    def test_revision_reads_only_tracked_baseline_and_survives_failed_publish(self):
        with self.assertRaises(ValueError):
            live_source.source_revision("example", "../another/view.py")
        first = live_source.source_revision("example", "view.py")
        self.assertEqual(first["state"], "current")
        self.assertEqual(first["disk_sha256"], first["published_sha256"])
        self.make_file("view.py", "broken(")
        self.assertEqual(live_source.source_revision("example", "view.py")["state"], "changed")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path)
        failed = live_source.source_revision("example", "view.py")
        self.assertEqual(failed["state"], "pending")
        self.assertEqual(failed["published_sha256"], first["published_sha256"])
        self.assertNotEqual(failed["disk_sha256"], first["disk_sha256"])

    def test_new_type_requires_explicit_base_and_inert_class_body(self):
        self.view.Base = object
        code = SOURCE + "\nclass Fresh(Base):\n    def label(self): return 'new'\n"
        self.make_file("view.py", code)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.info["system_services"]["live_type_bases"] = ["builtins:object"]
        for body in ("cache.append(5)", "def bad(self, x=cache.append(5)): pass", "@cache.append(5)\n    def f(self): pass"):
            self.make_file("view.py", SOURCE + "\nclass Fresh(Base):\n    " + body + "\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertFalse(hasattr(self.view, "Fresh"))
            self.assertEqual(self.view.cache, [])
        self.make_file("view.py", code)
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.Fresh().label(), "new")
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(self.view, "Fresh"))

    def test_new_context_managers_keep_bound_methods_and_rollback(self):
        import asyncio

        source = (
            "from contextlib import contextmanager, asynccontextmanager\n"
            + SOURCE
            + """
    @contextmanager
    def batch(self, n=2 * 3):
        yield self.number + n

    @asynccontextmanager
    async def writing(self):
        yield self.number
"""
        )
        view = self.view.View()
        self.make_file("view.py", source)
        self.assertTrue(self.refresh(self.path))
        saved = view.batch

        async def read():
            async with view.writing() as result:
                return result

        with saved() as result:
            self.assertEqual(result, 8)
        self.assertEqual(asyncio.run(read()), 2)
        self.make_file("view.py", source.replace("yield self.number", "yield 10"))
        self.make_file("services/__init__.py", "# edited")
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        with saved() as result:
            self.assertEqual(result, 8)
        self.assertTrue(self.refresh(self.path))
        with saved() as result:
            self.assertEqual(result, 16)
        self.assertEqual(asyncio.run(read()), 10)
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(view, "batch"))

    def test_shadowed_decorator_and_unsafe_defaults_never_run(self):
        from enum import Enum

        class State(Enum):
            READY = 1

        vars(self.view)["State"] = State
        vars(self.view)["contextmanager"] = lambda fn: self.fail("不能执行替身装饰器")
        for code in (
            "    @contextmanager\n    def batch(self): yield 0",
            "    def run(self, value=cache.append(1) * 2): pass",
            "    def run(self, value=State.__name__): pass",
            "    LIMIT = 'x' * 10000000",
            "    LIMIT = 1 // 0",
            "    LIMIT = 2 ** 80",
        ):
            self.make_file("view.py", SOURCE + code + "\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertEqual(self.view.cache, [])
        self.make_file(
            "view.py", SOURCE + "    LIMIT = 20 * 1024 * 1024\n    def run(self, state=State.READY): return state\n"
        )
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.View.LIMIT, 20971520)
        self.assertIs(self.view.View().run(), State.READY)

    def test_same_batch_exports_precede_imports_and_rollback_across_modules(self):
        # 消费者的文件名排在提供者前面，两者已加载。按文件名提交会读到旧值或找不到新函数。
        self.make_file("other.py", "from .view import added, CAPTION\nsize = 2\n")
        self.make_file("view.py", SOURCE.replace('"a"', '"b"') + "\ndef added(): return CAPTION\n")
        self.make_file("services/__init__.py", "# edited")
        self.assertFalse(self.refresh(self.extra, self.path, self.entry, accepted=False))
        for module in (self.extra_module, self.view):
            self.assertFalse(hasattr(module, "added"))
        self.assertEqual(self.view.CAPTION, "a")
        self.assertTrue(self.refresh(self.extra))
        self.assertIs(self.extra_module.added, self.view.added)
        self.assertEqual((self.extra_module.added(), self.extra_module.CAPTION), ("b", "b"))

    def test_import_cycle_is_diagnosed_before_mutating_the_batch(self):
        self.make_file("view.py", "from .other import size\n" + SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "from .view import CAPTION\nsize = 2\n")
        with self.assertRaisesRegex(ValueError, "循环依赖"):
            self.refresh(self.path, self.extra)
        report = live_source.reload_status("example")
        self.assertEqual((report["reason"], report["line"]), ("import_cycle", 1))
        self.assertEqual((self.view.CAPTION, self.extra_module.size), ("a", 1))
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual((self.view.CAPTION, self.view.size), ("b", 2))

    def test_unlisted_independent_module_skips_failure_but_respects_candidate_dependencies(self):
        from drifox_zero.loaders import _reload_groups

        self.info["reload_independent_modules"] = True
        self.make_file("other.py", "size = object()\n")
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        next_source = SOURCE.replace('"a"', '"b"')
        self.make_file("view.py", next_source)
        with patch.object(_reload_groups, "_dependencies", {}):
            live_source.prepare_changes("example", self.directory, [self.path])
            with patch.object(_reload_groups, "_imports", side_effect=AssertionError("主线程重新解析导入")):
                self.assertTrue(self.refresh(self.path))
            self.assertEqual(live_source.reload_status("example")["pending"], ["other.py"])
            self.assertEqual(self.view.CAPTION, "b")
            # 换成依赖失败模块的版本，预处理的旧结论不能让它跨过依赖发布。
            self.make_file("view.py", next_source.replace('"b"', '"c"'))
            live_source.prepare_changes("example", self.directory, [self.path])
            self.make_file("view.py", "from .other import size\n" + next_source.replace('"b"', '"c"'))
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertEqual(self.view.CAPTION, "b")
            self.make_file("other.py", "size = 3\n")
            self.assertTrue(self.refresh(self.extra))
            self.assertEqual((self.view.size, self.view.CAPTION), (3, "c"))

    def test_cached_helpers_never_return_previous_results_or_rejected_results(self):
        source = "from functools import lru_cache\n" + SOURCE
        source += "\n@lru_cache(maxsize=256)\ndef _cached(x): return x + 1\n"
        self.make_file("view.py", source)
        self.assertTrue(self.refresh(self.path))
        cached = self.view._cached
        self.assertEqual(cached(5), 6)
        self.make_file("view.py", source.replace("x + 1", "x + 2"))
        self.info["system_services"]["refresh"] = "validate"

        def fail(changes, undo):
            self.assertEqual(cached(5), 7)
            raise RuntimeError("拒绝试载")

        with patch("drifox_zero.application._resolve", return_value=fail), self.assertRaises(RuntimeError):
            self.refresh(self.path)
        self.assertEqual(cached(5), 6)
        self.info["system_services"].pop("refresh")
        self.assertTrue(self.refresh(self.path))
        self.assertIs(cached, self.view._cached)
        self.assertEqual(cached(5), 7)
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertNotIn("_cached", vars(self.view))

    def test_cache_factory_never_accepts_arbitrary_calls_or_unbounded_size(self):
        from functools import lru_cache

        for factory, arg in (
            (lambda **kw: self.fail("不能执行替换后的工厂"), "1"),
            (lru_cache, "None"),
            (lru_cache, "cache.append(1)"),
            (lru_cache, "1024 * 1024"),
        ):
            self.view.lru_cache = factory
            self.make_file("view.py", SOURCE + f"\n@lru_cache(maxsize={arg})\ndef _cached(x): return x\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertEqual(self.view.cache, [])
            self.assertNotIn("_cached", vars(self.view))

    def test_new_named_tuple_supports_inert_builtin_fields_only(self):
        source = "from typing import NamedTuple\n" + SOURCE
        source += "\nclass _FencePrefix(NamedTuple):\n    end: int\n    blocks: list[dict]\n"
        self.make_file("view.py", source)
        self.assertTrue(self.refresh(self.path))
        cls = self.view._FencePrefix
        self.assertEqual(cls.__module__, self.view.__name__)
        self.assertEqual(cls.__annotations__, {"end": int, "blocks": list[dict]})
        self.assertEqual(cls(3, []).end, 3)
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.view.list = type("Trap", (), {"__class_getitem__": lambda *args: self.fail("不能访问替身类型")})
        for annotation in ("list[dict]", "cache.clear()", "int = cache.clear()"):
            self.make_file("view.py", source.replace("list[dict]", annotation))
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertNotIn("_FencePrefix", vars(self.view))
            self.assertEqual(self.view.cache, [])

    def test_plain_queue_survives_edits_and_retires_without_pinning_the_module(self):
        import gc
        import weakref

        code = SOURCE + """
class _Queue:
    __slots__ = ("_cards",)
    def __init__(self, cards=()): self._cards = list(cards)
    def __len__(self): return len(self._cards)
    def __iter__(self): return iter(self._cards)
    def __contains__(self, card): return card in self._cards
    def pop(self): return self._cards.pop(0)
"""
        self.make_file("view.py", code)
        live_source.prepare_changes("example", self.directory, [self.path])
        self.assertTrue(self.refresh(self.path))
        queue = self.view._Queue([1, 2])
        first = queue.pop
        self.assertEqual(list(queue), [1, 2])
        self.assertIn(1, queue)
        self.make_file("view.py", code.replace("pop(0)", "pop()"))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(first(), 2)
        cls = weakref.ref(type(queue))
        self.make_file("services/__init__.py", "pass\n")
        self.make_file("view.py", SOURCE)
        self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
        self.assertIs(cls(), self.view._Queue)
        self.assertTrue(self.refresh(self.path))
        del queue, first
        gc.collect()
        self.assertIsNone(cls())

    def test_plain_class_never_runs_custom_initialization(self):
        for body in (
            "cache.append(1)",
            "data = cache.clear()",
            "def __del__(self): cache.append(1)",
            "def f(self, data=cache.clear()): pass",
            "__slots__ = cache.append(1)",
            "@cache.clear()\n    def run(self): pass",
        ):
            self.make_file("view.py", SOURCE + "\nclass _Queue:\n    " + body + "\n")
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertNotIn("_Queue", vars(self.view))
            self.assertEqual(self.view.cache, [])

    def test_original_private_declarations_retire_only_when_unused_and_still_owned(self):
        source = """import re
_MARKER_RE = re.compile("a.b", re.MULTILINE)
_MAX_BYTES = 20 * 1024 * 1024
_TOOL_CACHE: dict = {}
def _old(text): return _MARKER_RE.match(text)
class Queue:
    _FRAME_MS = 16
    def wait(self): return self._FRAME_MS
"""
        self.make_file("other.py", source)
        module = self.load(self.extra)
        live_source._sources.pop(self.extra)
        live_source.track("example", self.directory)
        callback = module.Queue().wait
        pattern = module._MARKER_RE
        for line in ('_MARKER_RE = re.compile("a.b", re.MULTILINE)', "    _FRAME_MS = 16"):
            self.make_file("other.py", source.replace(line, ""))
            with self.assertRaises(ValueError):
                self.refresh(self.extra)
            self.assertEqual(live_source.reload_status("example")["reason_detail"], "definition_in_use")
        updated = "import re\nclass Queue:\n    def wait(self): return 8\n"
        self.make_file("other.py", updated)
        module._TOOL_CACHE["live"] = True
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        self.assertIs(module._MARKER_RE, pattern)
        module._TOOL_CACHE.clear()
        module._MAX_BYTES = 1
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        self.assertEqual(module._MAX_BYTES, 1)
        module._MAX_BYTES = 20 * 1024 * 1024
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.extra, self.entry, accepted=False))
        self.assertIs(module._MARKER_RE, pattern)
        self.assertEqual(callback(), 16)
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(callback(), 8)
        self.assertNotIn("_FRAME_MS", vars(module.Queue))
        self.assertFalse({"_old", "_MARKER_RE", "_TOOL_CACHE", "_MAX_BYTES"}.intersection(vars(module)))

    def test_isolated_pending_file_does_not_block_independent_save(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"]}
        self.make_file("other.py", "size = 1\nif !\n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.extra)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.CAPTION, "b")
        self.assertEqual(live_source._retry[self.directory], {self.extra})
        report = live_source.reload_status("example")
        self.assertEqual(report["state"], "partial")
        self.assertEqual(report["pending"], ["other.py"])
        self.assertEqual(report["applied"], ["view.py"])
        report["pending"].clear()
        self.assertEqual(live_source.reload_status("example")["pending"], ["other.py"])
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(self.extra_module.size, 2)
        self.assertNotIn(self.directory, live_source._retry)
        self.assertEqual(live_source.reload_status("example")["state"], "committed")

    def test_standalone_save_can_retry_without_replaying_a_failed_consumer(self):
        self.info["reload_groups"] = {"panel": ["view.py"]}
        self.info["reload_independent_saves"] = ["panel"]
        self.make_file("other.py", "from .view import View\nsize = object()\n")
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        self.make_file("view.py", "bad(\n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path)
        self.assertEqual(live_source.reload_status("example")["file"], "view.py")
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with patch.object(live_source, "_analyze", wraps=live_source._analyze) as analyze:
            live_source.prepare_changes("example", self.directory, [self.path])
            self.assertTrue(self.refresh(self.path))
            self.assertEqual([c.args[0] for c in analyze.call_args_list], [self.path])
        self.assertEqual(self.view.View().label(), "b2")
        report = live_source.reload_status("example")
        self.assertEqual(
            (report["state"], report["applied"], report["pending"]), ("partial", ["view.py"], ["other.py"])
        )
        self.assertEqual(live_source.source_revision("example", "other.py")["state"], "pending")
        with self.assertRaises(ValueError):
            self.refresh()
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(self.extra_module.size, 2)
        self.assertFalse(live_source._retry)

    def test_standalone_save_preserves_failed_batch_and_dependency_boundaries(self):
        self.info["reload_groups"] = {"panel": ["view.py"]}
        self.info["reload_independent_saves"] = ["panel"]
        self.make_file("other.py", "size = object()\n")
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        # 新保存的控件读取待处理模块，不能越过它。即使随后移除导入，也要一起重试。
        self.make_file("view.py", "from .other import size\n" + SOURCE.replace('"a"', '"b"'))
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(self.view.CAPTION, "a")
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual((self.view.CAPTION, self.extra_module.size), ("b", 2))

    def test_standalone_save_keeps_simultaneous_saves_services_and_manifest_atomic(self):
        self.info["reload_groups"] = {"panel": ["view.py"]}
        self.info["reload_independent_saves"] = ["panel"]
        self.make_file("other.py", "size = object()\n")
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with self.assertRaises(ValueError):
            self.refresh(self.path, self.extra)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(self.view.CAPTION, "a")
        self.make_file("view.py", SOURCE)
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        for path in (self.entry, self.directory / ".drifox-plugin/plugin.json"):
            self.make_file("services/__init__.py", "# saved\n")
            self.assertFalse(self.refresh(path, accepted=False))
            self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
            self.assertFalse(self.refresh(self.path, accepted=False))
            self.assertEqual(self.view.CAPTION, "a")
            self.make_file("view.py", SOURCE)
            self.assertTrue(self.refresh(path))

    def test_groups_commit_independent_changes_on_same_save_and_rollback_siblings(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"]}
        self.info["system_services"]["refresh"] = "update"

        def refresh_views(changes, undo):
            if any(item.module is self.extra_module for item in changes):
                raise ValueError("unhealthy")

        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "size = 9\n")
        with patch("drifox_zero.application._resolve", return_value=refresh_views):
            with self.assertRaisesRegex(ValueError, "unhealthy"):
                self.refresh(self.path, self.extra)
        self.assertEqual(self.view.CAPTION, "b")
        self.assertEqual(self.extra_module.size, 1)
        self.assertEqual(live_source._retry[self.directory], {self.extra})
        self.assertEqual(live_source.reload_status("example")["state"], "partial")

    def test_unchanged_declared_helper_links_groups_transitively(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"], "helper": ["helper.py"]}
        self.info["reload_paths"]["helper.py"] = "services"
        self.make_file("helper.py", "from .view import CAPTION\n")
        live_source.track("example", self.directory)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "from .helper import CAPTION\nsize = object()\n")
        with self.assertRaises(ValueError):
            self.refresh(self.path, self.extra)
        self.assertEqual(self.view.CAPTION, "a")
        self.assertEqual(live_source._retry[self.directory], {self.path, self.extra})

    def test_unknown_dynamic_or_ambiguous_dependency_rejects_split(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"]}
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        for code in ("__import__('plugins.example.view')", "from .view import *", "from importlib import import_module as resolve"):
            self.make_file("other.py", f"{code}\nsize = object()\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path, self.extra)
            self.assertEqual(self.view.CAPTION, "a")
        self.info["reload_groups"]["extra"] = ["./view.py"]
        self.make_file("other.py", "size = object()\n")
        with self.assertRaises(ValueError):
            self.refresh(self.path, self.extra)
        self.assertEqual(self.view.CAPTION, "a")

    def test_group_rechecks_source_changed_during_previous_commit(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"]}
        self.info["system_services"]["refresh"] = "update"

        def save_again(changes, undo):
            if any(item.module is self.extra_module for item in changes):
                self.make_file("view.py", SOURCE.replace('"a"', '"c"'))

        self.make_file("other.py", "size = 2\n")
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with patch("drifox_zero.application._resolve", return_value=save_again):
            with self.assertRaisesRegex(RuntimeError, "再次改变"):
                self.refresh(self.extra, self.path)
            self.assertEqual((self.view.CAPTION, self.extra_module.size), ("a", 2))
            self.assertEqual(live_source._retry[self.directory], {self.path})
            self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.CAPTION, "c")

    def test_cross_import_or_entry_keeps_groups_atomic(self):
        self.info["reload_groups"] = {"panel": ["view.py"], "loader": ["other.py"]}
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        for code in ("from .view import CAPTION", "from . import view", "import plugins.example.view"):
            self.make_file("other.py", f"{code}\nsize = object()\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path, self.extra)
            self.assertEqual(self.view.CAPTION, "a")
        self.make_file("other.py", "size = 5\n")
        self.make_file("services/__init__.py", "# changed\n")
        self.assertFalse(self.refresh(self.path, self.extra, self.entry, accepted=False))
        self.assertEqual(self.view.CAPTION, "a")
        self.assertEqual(self.extra_module.size, 1)
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.extra_module.size, 5)

    def test_existing_callback_follows_session_across_multiple_publications(self):
        from drifox_zero import turns

        self.info["system_services"]["turn_bound"] = True
        old = turns.Version()
        view = self.view.View()
        label = view.label
        scale = view.scale
        for caption, number in (("b", 3), ("c", 4)):
            self.make_file("view.py", SOURCE.replace('"a"', f'"{caption}"').replace("k=2", f"k={number}")
                           .replace("self.raw + 1", f"self.raw + {number}"))
            self.assertTrue(self.refresh(self.path))
            self.assertEqual(label(), caption + str(number + 1))
            self.assertEqual(old.run(label), "a2")
            self.assertEqual(old.run(scale), 2)
            self.assertEqual(scale(), number)
            if caption == "b":
                middle = turns.Version()
        self.assertEqual(middle.run(label), "b4")
        self.assertEqual(middle.run(scale), 3)
        self.assertEqual(turns.Version().run(label), "c5")

    def test_shared_module_snapshot_covers_nested_reads_and_property_setters(self):
        from drifox_zero import turns

        source = SOURCE.replace("return CAPTION", "return (lambda: CAPTION)()").replace(
            "self.raw = value + 1", "self.raw = value + len(CAPTION)"
        )
        self.make_file("view.py", source)
        self.assertTrue(self.refresh(self.path))
        self.info["system_services"]["turn_bound"] = True
        old = turns.Version()
        view = self.view.View()
        self.make_file("view.py", source.replace('"a"', '"new"').replace("n*k", "n+k").replace("1, *, k=2", "3, *, k=2"))
        self.assertTrue(self.refresh(self.path))
        old.run(setattr, view, "number", 5)
        self.assertEqual(old.run(view.label), "a7")
        self.assertEqual(old.run(view.scale), 2)
        view.number = 5
        self.assertEqual(view.label(), "new9")
        self.assertEqual(view.scale(), 5)
        self.assertEqual(len({id(fn.__globals__) for fn in old._previous.values()}), 1)

    def test_lazy_import_uses_published_snapshot_before_first_use(self):
        from drifox_zero import turns

        self.info["system_services"]["turn_bound"] = True
        self.enterContext(patch.object(sys, "meta_path", list(sys.meta_path)))
        live_source.track_sources()
        self.make_file("other.py", "size = ???")
        turns.pin(self, "one")
        try:
            spec = live_source._TurnFinder.find_spec("plugins.example.other", [str(self.directory)])
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertEqual(module.size, 1)
            self.assertIsNone(live_source._TurnFinder.find_spec("plugins.example.other", [str(self.directory.parent)]))
        finally:
            turns.release(self, "one")

    def test_handle_migrates_bases_slots_and_rolls_back_health(self):
        from drifox_zero.live import LiveObject
        from drifox_zero.loaders._entrypoint import HealthCheckError

        source = """closed = []
class Base: pass
class Other:
    def value(self): return 3
class Data(Base):
    LIVE_SCHEMA = 1
    def dump_live(self): return self.payload
    def close_live(self): closed.append("old")
def __drifox_health__(): return True
"""
        self.make_file("other.py", source)
        module = self.load(self.extra)
        live_source._sources.pop(self.extra)
        live_source.track("example", self.directory)
        old = module.Data()
        old.payload = {"items": [8]}
        from drifox_zero import turns

        handle = LiveObject(old)
        session = turns.Version()
        new = source[:source.index("class Data")] + """class Data(Other):
    LIVE_SCHEMA = 2
    __slots__ = ("count",)
    @classmethod
    def restore_live(cls, version, data):
        obj = cls()
        obj.count = data["items"].pop() + version
        return obj
    def value(self): return self.count + super().value()
    def close_live(self): closed.append("new")
def __drifox_health__(): return False
"""
        self.make_file("other.py", new)
        live_source.prepare_changes("example", self.directory, [self.extra])
        with self.assertRaises(HealthCheckError):
            self.refresh(self.extra)
        self.assertIs(handle.current, old)
        self.assertIs(module.Data, type(old))
        self.assertEqual(old.payload, {"items": [8]})
        self.assertEqual(module.closed, ["new"])
        self.make_file("other.py", new.replace("return False", "return True"))
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(handle.current.value(), 12)
        self.assertIs(type(handle.current), module.Data)
        self.assertIs(session.run(lambda: handle.current), old)
        self.assertEqual(module.closed, ["new"])
        del session
        self.assertEqual(module.closed, ["new", "old"])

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

    def test_nested_reload_cannot_overwrite_outer_transaction(self):
        self.info["system_services"]["refresh"] = "sync"
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))

        def reenter(changes, undo):
            self.make_file("other.py", "size = 2\n")
            self.refresh(self.extra)

        with patch("drifox_zero.application._resolve", return_value=reenter):
            with self.assertRaisesRegex(RuntimeError, "尚未结束"):
                self.refresh(self.path)
        self.assertEqual((self.view.CAPTION, self.extra_module.size), ("a", 1))
        self.assertEqual(live_source.reload_status("example")["state"], "retained")
        with patch("drifox_zero.application._resolve", return_value=lambda *_: None):
            self.assertTrue(self.refresh(self.extra))
        self.assertEqual((self.view.CAPTION, self.extra_module.size), ("b", 2))

    def test_shutdown_during_view_refresh_does_not_restore_retired_state(self):
        self.info["system_services"]["refresh"] = "sync"
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        with patch("drifox_zero.application._resolve", return_value=lambda *_: live_source.clear()):
            with self.assertRaisesRegex(RuntimeError, "宿主已停止"):
                self.refresh(self.path, self.entry)
        self.assertEqual(self.view.CAPTION, "a")
        self.assertFalse(self.reloads or live_source._retry or live_source._sources or live_source.reload_status("example"))

    def test_worker_retains_only_the_changed_callable_and_rechecks_ownership(self):
        changed = SOURCE.replace("return CAPTION", 'return "ok" + CAPTION')
        self.make_file("view.py", changed)
        live_source.prepare_changes("example", self.directory, [self.path])
        self.assertEqual(len(live_source._prepared[self.path].codes), 1)
        instance = self.view.View()
        with patch.object(live_source, "_analyze", side_effect=AssertionError("recompiled")):
            self.assertTrue(self.refresh(self.path))
        self.assertEqual(instance.label(), "oka2")
        self.make_file("view.py", changed + "\n    marker = 2\n")
        live_source.prepare_changes("example", self.directory, [self.path])

        class Foreign:
            pass

        with patch.object(self.view, "View", Foreign), self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertFalse(hasattr(Foreign, "marker"))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(instance.marker, 2)

    def test_racing_same_length_save_does_not_apply_prepared_edit_or_diagnostic(self):
        for candidate in ('"x"', "!!?"):
            self.make_file("view.py", SOURCE.replace('"a"', candidate))
            live_source.prepare_changes("example", self.directory, [self.path])
            self.assertIn(self.path, live_source._prepared)
            stamp = self.path.stat()
            self.make_file("view.py", SOURCE.replace('"a"', '"y"'))
            os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(self.path.stat().st_size, stamp.st_size)
            self.assertTrue(self.refresh(self.path))
            self.assertEqual(self.view.CAPTION, "y")
            self.assertEqual(live_source.reload_status("example")["prepared"], 0)
            self.make_file("view.py", SOURCE)
            self.assertTrue(self.refresh(self.path))

    def test_prepared_error_aborts_full_batch_and_reports_line_without_reparsing(self):
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "# comment\nsize =\n")
        live_source.prepare_changes("example", self.directory, [self.path, self.extra])
        with patch.object(live_source, "_analyze", side_effect=AssertionError("recompiled")):
            with self.assertRaises(SyntaxError):
                self.refresh(self.path, self.extra)
        receipt = live_source.reload_status("example")
        self.assertEqual((receipt["file"], receipt["line"], receipt["state"]), ("other.py", 2, "retained"))
        self.assertEqual(self.view.CAPTION, "a")
        self.make_file("other.py", "size = 3\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual((self.view.CAPTION, self.extra_module.size), ("b", 3))

    def test_prepared_patch_rechecks_bytes_and_retains_only_the_edited_getter(self):
        self.enterContext(patch.object(live_source, "_prepared", {}))
        changed = SOURCE.replace("return self.raw + 1", "return self.raw + 2")
        self.make_file("view.py", changed)
        live_source.prepare_changes("example", self.directory, [self.path])
        plan = live_source._prepared[self.path]
        self.assertEqual([name for name, line in plan.codes], ["View.number"])
        original = self.view.View().number
        self.make_file("view.py", changed.replace("return self.raw + 2", "return self.raw + 3"))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(live_source.reload_status("example")["prepared"], 0)
        self.assertEqual(self.view.View().number, original + 2)

    def test_incompatible_preparation_checks_module_presence_and_source_again(self):
        changed = SOURCE.replace("class View:", "class View(list):")
        self.make_file("view.py", changed)
        live_source.prepare_changes("example", self.directory, [self.path])
        self.assertTrue(live_source._prepared[self.path].rejection)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.CAPTION, "b")
        self.make_file("view.py", changed)
        live_source.prepare_changes("example", self.directory, [self.path])
        del sys.modules[self.view.__name__]
        # 源码仍然能编译。已不在运行中的模块无需原位更新，也不能被预检强行导入。
        self.assertTrue(self.refresh(self.path))
        self.assertNotIn(self.view.__name__, sys.modules)
        self.assertFalse(live_source.missed_changes())

    def test_manifest_change_requires_fresh_bindings_even_for_identical_providers(self):
        manifest = self.directory / ".drifox-plugin/plugin.json"
        with patch("drifox_zero.capabilities.bootstrap.reload_system", return_value=True) as publish:
            self.make_file("services/__init__.py", "value = 1")
            self.assertTrue(live_source.refresh("example", self.directory, [self.entry]))
            self.assertTrue(publish.call_args.kwargs["_entry_only"])
            self.make_file("services/__init__.py", "value = 2")
            self.assertTrue(live_source.refresh("example", self.directory, [manifest, self.entry]))
            self.assertFalse(publish.call_args.kwargs["_entry_only"])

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

    def test_manifest_and_shared_source_commit_and_retry_together(self):
        manifest = self.directory / ".drifox-plugin/plugin.json"
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.make_file("other.py", "size = 5\n")
        self.assertFalse(self.refresh(self.path, manifest, accepted=False))
        self.assertEqual(self.view.View().label(), "a2")
        self.assertEqual(self.reloads, ["entry"])
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.reloads, ["entry", "entry"])
        self.assertEqual(self.view.View().label(), "b2")
        self.assertEqual(self.extra_module.size, 1)
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(self.extra_module.size, 5)
        self.assertEqual(self.reloads, ["entry", "entry"])

    def test_manual_retry_republishes_even_with_pending_sources(self):
        live_source.clear()
        live_source.track("example", self.directory)
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh())
        self.assertEqual(self.reloads, ["entry"])

    def _helper_package(self):
        package = types.ModuleType("plugins.example")
        package.__path__ = [str(self.directory)]
        self.enterContext(patch.dict(sys.modules, {package.__name__: package}))
        self.info["reload_paths"].update({"helper.py": "services", "leaf.py": "services"})
        return package

    def test_new_helper_import_and_later_edits_follow_same_binding(self):
        package = self._helper_package()
        leaf = self.make_file("leaf.py", "def value(): return 3\n")
        self.assertTrue(self.refresh(leaf))  # 编辑器先保存了被依赖模块
        self.assertNotIn("plugins.example.leaf", sys.modules)
        helper = self.make_file("helper.py", "from .leaf import value\ndef add(x=2): return x + value()\n")
        self.make_file("view.py", "from .helper import add as run\nfrom . import helper\n" + SOURCE)
        self.assertTrue(self.refresh(self.path, helper))
        self.assertIs(package.helper, sys.modules["plugins.example.helper"])
        self.assertIs(self.view.helper, package.helper)
        self.assertEqual(self.view.run(), 5)
        self.make_file("leaf.py", "def value(): return 9\n")
        self.assertTrue(self.refresh(leaf))
        self.assertEqual(self.view.run(), 11)

    def test_new_helper_import_rolls_back_with_service_rejection(self):
        package = self._helper_package()
        helper = self.make_file("helper.py", "def read(): return 1\n")
        self.make_file("view.py", "from .helper import read\n" + SOURCE)
        self.make_file("services/__init__.py", "pass\n")
        self.assertFalse(self.refresh(self.path, helper, self.entry, accepted=False))
        self.assertNotIn("plugins.example.helper", sys.modules)
        self.assertNotIn("helper", vars(package))
        self.assertNotIn("read", vars(self.view))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.read(), 1)

    def test_new_helper_rejects_side_effects_cycles_and_foreign_imports(self):
        package = self._helper_package()
        self.make_file("view.py", "from .helper import read\n" + SOURCE)
        for statement in ("cache.append(3)", "from .helper import read", "from plugins.elsewhere import name",
                          "import missing_unknown_module", "@cache.append(4)"):
            helper = self.make_file("helper.py", "from .view import cache\n" + statement + "\ndef read(): return 1\n")
            with self.assertRaises(ValueError):
                self.refresh(helper, self.path)
            self.assertNotIn("plugins.example.helper", sys.modules)
            self.assertNotIn("helper", vars(package))
            self.assertEqual(self.view.cache, [])

    def test_plain_import_bindings_update_without_executing_imports(self):
        self.assertFalse(hasattr(self.view, "sys"))
        self.assertFalse(hasattr(self.view, "os_alias"))
        self.make_file("view.py", "import sys\nimport os as os_alias\n" + SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertIs(self.view.sys, sys)
        self.assertIs(self.view.os_alias, os)
        self.make_file("view.py", "import definitely_not_loaded_xyz\n" + SOURCE)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        receipt = live_source.reload_status("example")
        self.assertEqual(
            (receipt["state"], receipt["reason"], receipt["file"], receipt["line"]),
            ("retained", "import_unavailable", "view.py", 1),
        )
        self.assertEqual(receipt["symbol"], "definitely_not_loaded_xyz")
        self.assertNotIn("未就绪", str(receipt))
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(self.view, "sys"))
        self.assertFalse(hasattr(self.view, "os_alias"))

    def test_original_plain_import_can_be_removed_only_if_binding_is_unchanged(self):
        self.make_file("view.py", "import sys as runtime\n" + SOURCE)
        live_source.clear()
        live_source.track("example", self.directory)
        module = self.load(self.path)
        self.make_file("view.py", SOURCE)
        vars(module)["runtime"] = os
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertIs(module.runtime, os)
        vars(module)["runtime"] = sys
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(module, "runtime"))

    def test_removing_module_import_ignores_locally_shadowed_uses(self):
        uses_module = "import os\n" + SOURCE.replace(
            "def label(self):", "def where(self):\n        return os.sep\n\n    def label(self):"
        )
        self.make_file("view.py", uses_module)
        self.assertTrue(self.refresh(self.path))
        self.assertIs(self.view.os, os)
        local_import = SOURCE.replace(
            "def label(self):", "def where(self):\n        import os\n        return os.sep\n\n    def label(self):"
        )
        self.make_file("view.py", local_import)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(self.view, "os"))
        self.assertEqual(self.view.View().where(), os.sep)
        self.make_file("view.py", uses_module)
        self.assertTrue(self.refresh(self.path))
        unshadowed = SOURCE.replace(
            "def label(self):", "def where(self):\n        return os.sep\n\n    def label(self):"
        )
        self.make_file("view.py", unshadowed)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(live_source.reload_status("example")["reason_detail"], "import_in_use")

    def test_shadowed_plain_method_can_be_cleaned_up_without_replacing_bound_callback(self):
        duplicate = "    def label(self): return 'hidden'\n"
        old = SOURCE.replace("    @staticmethod", duplicate + "    @staticmethod")
        self.make_file("view.py", old)
        live_source.clear()
        live_source.track("example", self.directory)
        callback = self.load(self.path).View().label
        # 两个同名方法一起删除时，指出原来生效的最后一个方法和旧行号。
        self.make_file("view.py", SOURCE.replace("def label(", "def renamed("))
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        receipt = live_source.reload_status("example")
        self.assertEqual((receipt["reason"], receipt["symbol"]), ("definition_removed", "View.label"))
        self.assertEqual(receipt["line"], old.splitlines().index("    def label(self):") + 1)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(callback(), "b2")

    def test_shadowed_method_with_side_effects_or_alias_still_blocks_reload(self):
        for first in (
            "    def label(self, value=cache.clear()): pass\n",
            "    @staticmethod\n    def label(): pass\n",
            "    def label(self): pass\n    old = label\n",
        ):
            self.make_file("view.py", SOURCE.replace("    def label", first + "    def label"))
            with self.assertRaises(ValueError):
                self.refresh(self.path)
            self.assertEqual(self.view.View().label(), "a2")

    def test_structure_rejection_receipt_reports_reason_detail_and_line(self):
        changed = SOURCE + "\nif True:\n    pass\n"
        expected = changed.splitlines().index("if True:") + 1
        self.make_file("view.py", changed)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        receipt = live_source.reload_status("example")
        self.assertEqual((receipt["state"], receipt["reason"]), ("retained", "incompatible_structure"))
        self.assertEqual((receipt["reason_detail"], receipt["file"], receipt["line"]),
                         ("initialization_changed", "view.py", expected))
        self.assertNotIn("pass", str(receipt))
        self.make_file("view.py", "from os import *\n" + SOURCE)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        receipt = live_source.reload_status("example")
        self.assertEqual((receipt["reason_detail"], receipt["line"]), ("import_changed", 1))
        self.make_file("view.py", SOURCE)
        self.assertTrue(self.refresh(self.path))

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

    def test_constant_table_updates_but_not_runtime_state(self):
        first = SOURCE + '    _STATES = {"idle": ("空闲", "chat")}\n'
        self.make_file("view.py", first)
        self.assertTrue(self.refresh(self.path))
        changed = first.replace("空闲", "就绪")
        self.make_file("view.py", changed)
        self.assertTrue(self.refresh(self.path))
        table = self.view.View._STATES
        self.assertEqual(table["idle"], ("就绪", "chat"))
        for declaration in ('CACHE = {"x": []}', 'cache2 = {"x": 1}', 'BAD = {"x": cache.append(1)}'):
            self.make_file("view.py", changed + declaration + "\n")
            with self.assertRaises(ValueError):
                self.refresh(self.path)
        self.assertEqual(self.view.cache, [])
        table["idle"] = ("运行值", "chat")
        self.make_file("view.py", first)
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertIs(self.view.View._STATES, table)
        self.assertEqual(table["idle"][0], "运行值")

    def test_schema_upgrade_passes_previous_class_to_views(self):
        source = 'class Leaf:\n    LIVE_SCHEMA = 1\n'
        self.make_file("other.py", source)
        module = self.load(self.extra)
        live_source._sources.pop(self.extra)
        live_source.track("example", self.directory)
        old = module.Leaf
        self.info["system_services"]["refresh"] = "sync"
        self.make_file("other.py", source.replace("1", "2"))
        seen = []
        with patch("drifox_zero.application._resolve", return_value=lambda changes, undo: seen.extend(changes)):
            self.assertTrue(self.refresh(self.extra))
        self.assertIs(seen[0].previous_type, old)
        self.assertIsNot(old, module.Leaf)

    def test_new_builtin_method_descriptors_are_reversible(self):
        extra = ('    @classmethod\n    def create(cls): return cls()\n'
                 '    @staticmethod\n    def double(x=3): return x*2\n')
        self.make_file('view.py', SOURCE + extra)
        self.assertTrue(self.refresh(self.path))
        obj = self.view.View.create()
        self.assertIs(type(obj), self.view.View)
        self.assertEqual(obj.double(), 6)
        self.make_file('view.py', SOURCE)
        self.assertTrue(self.refresh(self.path))
        self.assertFalse(hasattr(obj, 'create'))
        self.assertFalse(hasattr(obj, 'double'))
        self.view.classmethod = lambda fn: self.fail('不得执行遮蔽的装饰器')
        self.make_file('view.py', SOURCE + extra)
        with self.assertRaises(ValueError):
            self.refresh(self.path)

    def test_enum_table_never_resolves_arbitrary_attributes(self):
        from enum import Enum

        class State(Enum):
            READY = 1

        self.view.State = State
        self.make_file("view.py", SOURCE + 'STATES = {"a": {"b": (State.READY, 1)}}\n')
        self.assertTrue(self.refresh(self.path))
        self.assertIs(self.view.STATES["a"]["b"][0], State.READY)
        self.make_file("view.py", SOURCE + 'STATES = {"a": {"b": (State.__name__, 1)}}\n')
        with self.assertRaises(ValueError):
            self.refresh(self.path)

    def test_managed_instance_cannot_publish_a_missing_dependency(self):
        from drifox_zero.live import LiveObject

        source = 'class Job:\n    LIVE_SCHEMA = 1\n    def __init__(self): pass\n    def read(self): return 1\n'
        self.make_file("other.py", source)
        module = self.load(self.extra)
        live_source._sources.pop(self.extra)
        live_source.track("example", self.directory)
        handle = LiveObject(module.Job())
        broken = source.replace("pass", "self.pending = False; self.clock = factory()").replace("return 1", "return self.clock")
        self.make_file("other.py", broken)
        with self.assertRaises(ValueError):
            self.refresh(self.extra)
        self.assertEqual(handle.current.read(), 1)
        self.assertFalse(hasattr(handle.current, "pending"))
        receipt = live_source.reload_status("example")
        self.assertEqual((receipt["state"], receipt["reason"], receipt["symbol"]),
                         ("retained", "missing_instance_field", "Job.clock"))
        self.assertNotIn("fields_migrated", receipt)
        self.make_file("other.py", broken.replace("factory()", "9"))
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(handle.current.read(), 9)
        receipt = live_source.reload_status("example")
        self.assertEqual(receipt["fields_migrated"], 2)
        self.assertEqual(receipt["validation"], "passed")
        self.assertEqual(receipt["methods_replaced"], 2)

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

    def test_reload_timing_only_reports_visited_stages_and_never_leaks_internal_clock(self):
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.info["system_services"]["refresh"] = "sync"
        with patch("drifox_zero.application._resolve", return_value=lambda changes, undo: None):
            self.assertTrue(self.refresh(self.path))
        result = live_source.reload_status("example")
        self.assertNotIn("_since", result)
        self.assertNotIn("services_ms", result)
        for stage in ("source", "definitions", "views", "commit"):
            self.assertTrue(0 <= result[stage + "_ms"] <= result["elapsed_ms"])
        self.make_file("services/__init__.py", "pass")
        self.assertFalse(self.refresh(self.entry, accepted=False))
        failed = live_source.reload_status("example")
        self.assertEqual(failed["stage"], "services")
        self.assertLessEqual(failed["services_ms"], failed["elapsed_ms"])
        self.assertNotIn("views_ms", failed)
        self.assertNotIn("commit_ms", failed)
        self.assertNotIn("_since", failed)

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

    def test_skip_identical_edits_only_outside_pending_transactions(self):
        def unchanged(*files):
            return live_source.prepare_changes("example", self.directory, files)

        self.enterContext(patch.object(live_source, "_receipts", {}))
        self.enterContext(patch.object(live_source, "_prepared", {}))
        self.assertTrue(unchanged(self.path, self.extra))
        self.assertFalse(unchanged(self.path, self.entry))
        self.assertFalse(unchanged(self.directory / "missing.py"))
        self.make_file("other.py", "size = 2\n")
        self.assertFalse(unchanged(self.path, self.extra))
        self.assertTrue(self.refresh(self.extra))
        self.assertTrue(unchanged(self.extra))
        self.make_file("view.py", "invalid =")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path)
        self.make_file("view.py", SOURCE)
        self.assertFalse(unchanged(self.path))
        self.assertTrue(self.refresh(self.path))
        self.assertTrue(unchanged(self.path))

    def test_large_batch_prepares_only_changes_and_keeps_transaction_atomic(self):
        peers = [self.make_file(f"peer{i}.py", "number = 1\n") for i in range(12)]
        self.info["reload_paths"].update({p.name: "services" for p in peers})
        live_source.track("example", self.directory)
        self.assertTrue(live_source.prepare_changes("example", self.directory, peers))
        self.make_file("other.py", "size = 2\n")
        self.make_file(peers[-1].name, "number = ")
        files = [*peers, self.extra]
        self.assertFalse(live_source.prepare_changes("example", self.directory, files))
        self.assertEqual(set(live_source._prepared), {peers[-1], self.extra})
        with self.assertRaises(SyntaxError):
            self.refresh(*files)
        self.assertEqual(self.extra_module.size, 1)
        self.make_file(peers[-1].name, "number = 2\n")
        live_source.prepare_changes("example", self.directory, [peers[-1]])
        self.assertTrue(self.refresh(peers[-1]))
        self.assertEqual(self.extra_module.size, 2)
        self.assertFalse(live_source._retry)

    def test_batch_compilation_and_read_budget_remain_bounded(self):
        paths = [self.make_file(f"peer{i}.py", "number = 1\n") for i in range(12)]
        self.info["reload_paths"].update({p.name: "services" for p in paths})
        live_source.track("example", self.directory)
        for path in paths:
            self.make_file(path.name, "number = 2\n")
        with patch.object(live_source, "_analyze", wraps=live_source._analyze) as analyze:
            self.assertFalse(live_source.prepare_changes("example", self.directory, paths))
            self.assertEqual(analyze.call_count, live_source._MAX_FILES)
            self.assertEqual(len(live_source._prepared), live_source._MAX_FILES)
        with patch.object(live_source, "_read_source") as read:
            self.assertFalse(live_source.prepare_changes("example", self.directory, paths * 12))
            read.assert_not_called()
        self.assertTrue(self.refresh(*paths))
        self.assertEqual(live_source.reload_status("example")["files"], len(paths))

    def test_resave_during_single_large_analysis_checks_latest_bytes_once(self):
        text = SOURCE + "# padding\n" * 15000
        self.make_file("view.py", text.replace('"a"', '"b"'))
        stamp = self.path.stat()
        calls = []

        def save_during_analysis(*args):
            calls.append(args[3])
            if len(calls) == 1:
                self.make_file("view.py", text.replace('"a"', '"c"'))
                os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return live_source._analyze(*args)

        live_source.prepare_changes("example", self.directory, [self.path], analyze=save_during_analysis)
        self.assertEqual(len(calls), 2)
        with patch.object(live_source, "_analyze", side_effect=AssertionError("主线程重复解析新版本")):
            self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.CAPTION, "c")

    def test_prepare_held_batch_only_when_imports_require_joint_retry(self):
        self.info.update(reload_independent_modules=True, reload_groups={})
        self.make_file("other.py", "size =\n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.extra)
        self.make_file("other.py", "size = 2\n")
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        live_source.prepare_changes("example", self.directory, [self.path])
        self.assertEqual(set(live_source._prepared), {self.path})
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.extra_module.size, 1)
        # 原本独立的窗口新增动态加载。导入边界无法确认，提交时必须一起重试。
        self.make_file("view.py", SOURCE.replace("return CAPTION", 'return __import__("sys").platform + CAPTION'))
        live_source.prepare_changes("example", self.directory, [self.path])
        with patch.object(live_source, "_analyze", side_effect=AssertionError("主线程重复解析待修复文件")):
            self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.extra_module.size, 2)
        self.assertEqual(live_source.reload_status("example")["prepared"], 2)
        self.assertFalse(live_source._retry)

    def test_repair_reuses_prior_analysis_and_prepares_expired_siblings(self):
        for expired in (False, True):
            with self.subTest(expired=expired), patch.object(live_source, "_prepared", {}):
                number = 3 if expired else 2
                self.make_file("other.py", f"size = {number}\n")
                self.make_file("view.py", "broken =")
                live_source.prepare_changes("example", self.directory, [self.extra, self.path])
                with self.assertRaises(SyntaxError):
                    self.refresh(self.extra, self.path)
                self.assertEqual(self.extra_module.size, number - 1)
                if expired:
                    live_source._prepared.clear()
                self.make_file("view.py", SOURCE.replace('"a"', f'"{number}"'))
                with patch.object(live_source, "_analyze", wraps=live_source._analyze) as analyze:
                    self.assertFalse(live_source.prepare_changes("example", self.directory, [self.path]))
                    self.assertEqual(analyze.call_count, 2 if expired else 1)
                with patch.object(live_source, "_analyze", side_effect=AssertionError("主线程重复解析")):
                    self.assertTrue(self.refresh(self.path))
                self.assertEqual(self.extra_module.size, number)
                self.assertEqual(self.view.CAPTION, str(number))
                self.assertFalse(live_source._prepared)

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

    def test_repeated_rejections_do_not_pin_rejected_code_or_discard_first_version(self):
        from drifox_zero import turns

        self.info["system_services"]["turn_bound"] = True
        old = turns.Version()
        callback = self.view.View().label
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path))
        newer = turns.Version()
        saved = old._previous.copy()
        for number in range(5):
            self.make_file("view.py", SOURCE.replace('"a"', '"c"').replace("n=1", f"n={number}"))
            self.make_file("services/__init__.py", f"n={number}")
            self.assertFalse(self.refresh(self.path, self.entry, accepted=False))
            self.assertEqual(old._previous, saved)
            self.assertFalse(newer._previous)
            self.assertEqual(old.run(callback), "a2")
            self.assertEqual(newer.run(callback), "b2")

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

    def test_deleted_tracked_source_is_skipped_and_restored_file_updates_again(self):
        self.extra.unlink()
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path, self.extra))
        self.assertEqual(self.view.CAPTION, "b")
        self.assertFalse(live_source._retry)
        # 重新出现时旧基线仍可比较，不能丢掉已发布版本。
        self.make_file("other.py", "size = 2\n")
        self.assertTrue(self.refresh(self.extra))
        self.assertEqual(self.extra_module.size, 2)

    def test_deleted_tracked_source_does_not_keep_failed_batch_pending(self):
        self.extra.unlink()
        self.make_file("view.py", "broken =\n")
        with self.assertRaises(SyntaxError):
            self.refresh(self.path, self.extra)
        self.assertEqual(live_source._retry[self.directory], {self.path, self.extra})
        self.make_file("view.py", SOURCE.replace('"a"', '"c"'))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual(self.view.CAPTION, "c")
        self.assertFalse(live_source._retry)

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

    def test_dataclass_field_changes_cannot_publish_new_callers_with_an_old_constructor(self):
        source = """from dataclasses import dataclass
@dataclass
class Config:
    active: bool = False
def create():
    return Config()
"""
        self.make_file("other.py", source)
        module = self.load(self.extra)
        live_source._sources.pop(self.extra)
        live_source.track("example", self.directory)
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        for change in ("    runtime: bool = True", "    active: bool = True"):
            with self.subTest(change=change):
                field = "    active: bool = False"
                new = field + "\n" + change if "runtime" in change else change
                update = source.replace(field, new)
                if "runtime" in change:
                    update = update.replace("return Config()", "return Config(runtime=True)")
                self.make_file("other.py", update)
                with self.assertRaises(ValueError):
                    self.refresh(self.path, self.extra)
                receipt = live_source.reload_status("example")
                self.assertEqual(receipt["reason"], "dataclass_field_changed")
                self.assertEqual(receipt["file"], "other.py")
                self.assertFalse(module.create().active)
                self.assertFalse(hasattr(module.Config, "runtime"))
                self.assertEqual(self.view.CAPTION, "a")
        self.make_file("other.py", source.replace("return Config()", "return Config(active=True)"))
        self.assertTrue(self.refresh(self.extra))
        self.assertTrue(module.create().active)
        self.assertEqual(self.view.CAPTION, "b")

    def test_trailing_optional_positional_keeps_old_callback_contract(self):
        view = self.view.View()
        callback = view.label
        updated = SOURCE.replace("label(self)", "label(self, suffix='!')").replace(
            "return CAPTION + str(self.number)", "return CAPTION + str(self.number) + suffix"
        )
        self.make_file("view.py", updated)
        self.assertTrue(self.refresh(self.path))
        self.assertEqual((callback(), callback("?")), ("a2!", "a2?"))
        self.make_file("view.py", updated.replace("suffix='!'", "suffix, extra=''"))
        with self.assertRaises(ValueError):
            self.refresh(self.path)
        self.assertEqual(callback(), "a2!")

    def test_annotation_only_edit_does_not_reset_runtime_state(self):
        cache = self.view.cache
        cache.append("draft")
        self.make_file("view.py", SOURCE.replace("cache = []", "cache: list[str] = []"))
        self.assertTrue(self.refresh(self.path))
        self.assertIs(self.view.cache, cache)
        self.assertEqual(cache, ["draft"])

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

    def test_rejected_callback_reports_reason_and_retries_the_entire_batch(self):
        callback = self.view.View().label
        self.make_file("other.py", "size = 2\n")
        self.make_file("view.py", SOURCE.replace("def label(self):", "def label(self, required):"))
        with self.assertRaises(ValueError):
            self.refresh(self.extra, self.path)
        receipt = live_source.reload_status("example")
        self.assertEqual(receipt["state"], "retained")
        self.assertEqual(receipt["reason"], "callback_signature_changed")
        self.assertEqual(receipt["file"], "view.py")
        self.assertNotIn("required", str(receipt))
        self.assertEqual((callback(), self.extra_module.size), ("a2", 1))
        self.make_file("view.py", SOURCE.replace('"a"', '"b"'))
        self.assertTrue(self.refresh(self.path))
        self.assertEqual((callback(), self.extra_module.size), ("b2", 2))
        self.assertEqual(live_source.reload_status("example")["generation"], 1)

    def test_incompatible_updates_never_reset_state_or_execute_module(self):
        view = self.view.View()
        for source in (
            "import drifox_missing_module_for_test\n" + SOURCE,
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
