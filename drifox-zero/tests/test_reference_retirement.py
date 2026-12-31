"""远端引用、接口与信号均随所属能力解绑。"""

import gc
import unittest
from threading import Event
from types import SimpleNamespace
from weakref import ref

from drifox_zero.capabilities.references import Interface, References, Signal
from drifox_zero.capabilities.scope import PluginScope


class ReferenceRetirementTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.table = References(SimpleNamespace(closed=Event(), send=lambda **kw: self.sent.append(kw)))
        self.addCleanup(self.table.clear)

    def test_discard_uses_check_identity_and_keeps_other_bindings(self):
        class PointLookups(dict):
            def __iter__(self):
                raise AssertionError("释放一个能力不应遍历其它远端引用")

            items = keys = values = __iter__

        table = self.table
        first, other = [], []  # 相等但不是同一个对象，也不能用作字典键。
        a = table.encode(lambda: 1, first)
        bc = table.encode([lambda: 2, lambda: 3], first)
        d = table.encode(lambda: 4, other)
        assert isinstance(a, dict) and isinstance(bc, list) and isinstance(d, dict)
        b, c = bc
        table.entries = PointLookups(table.entries)
        table.drop(a["key"])
        table.discard(first)
        table.discard(first)
        for obj in (a, b, c):
            self.assertNotIn(obj["key"], table.entries)
        self.assertIn(d["key"], table.entries)
        table.discard(other)
        self.assertFalse(table.entries)

    def test_dropped_reference_and_decode_guard_do_not_wait_for_cyclic_gc(self):
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)

        def encode_one():
            def callback():
                return None

            data = self.table.encode({"nested": [callback]})
            assert isinstance(data, dict)
            self.table.drop(data["nested"][0]["key"])
            return ref(callback)

        def decode_one():
            def check():
                return None

            self.assertEqual(self.table.decode({"nested": [42]}, check), {"nested": [42]})
            return ref(check)

        with self.subTest("encode"):
            self.assertIsNone(encode_one()())
        with self.subTest("decode"):
            self.assertIsNone(decode_one()())

    def test_interface_children_release_and_saved_method_remains_usable(self):
        data = self.table.encode(object(), interface={"children": {"model": ["read"]}})
        self.table.channel.call = lambda op, **kw: kw["member"]
        target = self.table.decode(data)
        assert isinstance(data, dict) and isinstance(target, Interface)
        read = getattr(target, "model").read
        del target
        self.assertEqual(read(), "model.read")
        self.assertEqual(self.sent, [])
        del read
        self.assertEqual(self.sent, [{"op": "drop", "data": {"key": data["key"]}}])

    def test_distinct_equal_guards_do_not_reuse_the_same_proxy(self):
        class Guard:
            def __hash__(self):
                return 0

            def __eq__(self, other):
                return isinstance(other, Guard)

            def __call__(self):
                pass

        first, second = Guard(), Guard()
        target = object()

        def view(guard):
            data = self.table.encode(target, guard, interface={"methods": ["read"]})
            return self.table.decode(data, guard)

        current = view(first)
        self.assertIs(current, view(first))
        self.assertIsNot(current, view(second))

    def test_repeated_decode_only_releases_redundant_keys(self):
        target = object()
        api = {"methods": ["read"]}
        data = self.table.encode(target, interface=api)
        proxy = self.table.decode(data)
        self.assertIs(proxy, self.table.decode(data))
        self.assertEqual(self.sent, [])
        repeated = self.table.encode(target, interface=api)
        assert isinstance(repeated, dict)
        self.assertIs(proxy, self.table.decode(repeated))
        self.assertEqual(self.sent, [{"op": "drop", "data": {"key": repeated["key"]}}])

    def test_disconnect_releases_every_subscription_for_one_slot(self):
        stops = []

        class Target:
            def _invoke(self, name, callback):
                return lambda: stops.append(callback())

        target = Target()
        signal = Signal(target, "event")

        def first():
            return 1

        def second():
            return 2

        signal.connect(first)
        signal.connect(second)
        signal.connect(first)
        signal.disconnect(first)
        signal.disconnect(first)
        self.assertEqual(stops, [1, 1])
        signal.disconnect(second)
        self.assertEqual(stops, [1, 1, 2])

    def test_disposed_subscription_is_disconnected_when_registration_fails(self):
        scope = PluginScope("viewer")

        def check():
            pass

        setattr(check, "scope", scope)
        active = []

        def connect(callback):
            active.append(callback)
            scope.close()

        target = SimpleNamespace(event=SimpleNamespace(connect=connect, disconnect=active.remove))
        data = self.table.encode(target, check, interface={"signals": ["event"]})
        assert isinstance(data, dict)
        args = self.table.encode([[lambda: 1], {}])
        with self.assertRaises(RuntimeError):
            self.table.execute(data["key"], "event", args)
        self.assertFalse(active)
