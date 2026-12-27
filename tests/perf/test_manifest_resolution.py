"""按随包插件的真实声明规模测量授权检查和 UI 能力池构建。"""

import json
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest

from drifox_zero import manager
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.perf
@pytest.mark.parametrize("name", ["history-manager", "qt_frontend"])
def test_manifest_resolution(monkeypatch, name):
    path = Path(__file__).resolve().parents[2] / "plugins" / name
    manifest = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())
    info = SimpleNamespace(manifest=manifest, path=path)
    pm = SimpleNamespace(get_plugin=lambda _: info)
    monkeypatch.setattr(manager, "get_manager", lambda: pm)
    reg = CapabilityRegistry()
    try:
        expected = reg.resolve_declared(name)
        assert expected
        host = object()

        def resolve():
            return reg.resolve_declared(name)

        def build():
            return reg.build_pool(surface="ui", plugin=name, host=host)

        for action in (resolve, build):
            action()
            times = []
            for _ in range(17):
                start = perf_counter_ns()
                for _ in range(1000):
                    action()
                times.append((perf_counter_ns() - start) / 1e6)
            print(
                f"{name} {len(manifest['capabilities'])} grants {action.__name__} x1000 median_ms={median(times):.3f}"
            )
        assert resolve() is expected
        manifest["capabilities"].clear()
        assert resolve() == frozenset()
    finally:
        reg.clear()


@pytest.mark.perf
def test_bind_plugin_actions():
    class Reader:
        def read(self, value):
            return value

    reader = Reader()
    actions = {f"op{i}": reader.read if i % 2 else lambda value: value for i in range(24)}
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: actions, surface="ui")

    def bind():
        pool = reg.build_pool(surface="ui", plugin="example", declared={"session.read"}, host=reader)
        return pool["session.read"]

    try:
        api = bind()
        assert api["op1"](123) == 123
        times = []
        for _ in range(15):
            start = perf_counter_ns()
            for _ in range(100):
                api = bind()
            times.append((perf_counter_ns() - start) / 1e6)
        assert all(action(42) == 42 for action in api.values())
        print(f"bind 24 actions x100 median_ms={median(times):.3f}")
    finally:
        reg.clear()
