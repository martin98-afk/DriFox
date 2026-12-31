"""存量对象只能在写入边界之外更新，并须满足新方法所需的字段。"""

import ast
import sys
import unittest

from drifox_zero import live
from drifox_zero.live_instances import MigrationError
from drifox_zero.loaders.live_source import Change, ReloadTransaction


def change(owner, name, first, second):
    def method(body):
        return ast.parse(f"def {name}(self): {body}").body[0]

    return Change(sys.modules[__name__], owner, name, method(first), method(second))


class LiveMigrationTests(unittest.TestCase):
    def test_same_thread_reload_during_shared_write_does_not_drop_the_tail(self):
        class Stream:
            LIVE_SCHEMA = 1

            def __init__(self):
                self.parts = []

            def write(self, refresh):
                self.parts.append("start")
                try:
                    refresh()
                finally:
                    self.parts.append("end")

            def dump_live(self):
                return list(self.parts)

        class Updated(Stream):
            LIVE_SCHEMA = 2

            @classmethod
            def restore_live(cls, version, state):
                result = cls()
                result.parts = state
                return result

        def refresh():
            with ReloadTransaction() as undo:
                live.rebuild(Stream, Updated, undo)
                undo.commit()

        stream = live.LiveObject(Stream(), shared=True)
        with self.assertRaisesRegex(RuntimeError, "写入"):
            stream.invoke("write", refresh)
        refresh()
        self.assertEqual(stream.invoke("dump_live"), ["start", "end"])

    def test_method_only_change_never_reads_an_instance_dict_property(self):
        class Item:
            LIVE_SCHEMA = 1

            @property
            def __dict__(self):
                raise AssertionError("仅更换方法时不应读取实例字典")

        handle = live.LiveObject(Item())
        updates = (change(Item, "read", "return 1", "return 2"),)
        with ReloadTransaction() as undo:
            live.migrate_instances([handle], updates, undo)
            self.assertEqual(undo.metrics["instances_checked"], 1)

    def test_unset_slot_cannot_satisfy_a_new_read(self):
        class Job:
            LIVE_SCHEMA = 1
            __slots__ = ("count",)

        handle = live.LiveObject(Job())
        updates = (
            change(Job, "__init__", "pass", "self.count = 0"),
            change(Job, "read", "return 1", "return self.count"),
        )
        with self.assertRaisesRegex(MigrationError, "missing_instance_field.*count"), ReloadTransaction() as undo:
            live.migrate_instances([handle], updates, undo)
        handle.current.count = 7
        with ReloadTransaction() as undo:
            live.migrate_instances([handle], updates, undo)
            self.assertEqual(handle.current.count, 7)

    def test_seeded_mutable_fields_are_private_and_rollback_preserves_earlier_values(self):
        class Item:
            LIVE_SCHEMA = 1

        first, second = live.LiveObject(Item()), live.LiveObject(Item())
        first.current.count = 8
        updates = (change(Item, "__init__", "pass", "self.count = 0; self.enabled = False; self.history = []"),)
        with ReloadTransaction() as undo:
            live.migrate_instances([first, second], updates, undo)
            self.assertEqual(undo.metrics["fields_migrated"], 5)
            self.assertEqual((first.current.count, second.current.count), (8, 0))
            first.current.history.append(1)
            self.assertEqual(second.current.history, [])
        self.assertEqual(vars(first.current), {"count": 8})
        self.assertEqual(vars(second.current), {})
