"""相同的局部修改分别测量主线程提交时间、全流程时间和无关授权规模的影响。"""

import sys
import types
from statistics import median, quantiles
from time import perf_counter

import pytest

from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import live_source
from tools.eol_guard import write_text_keep_eol


def report(label, times):
    p95 = quantiles(times, n=100, method="inclusive")[94]
    print(f"{label} median_ms={median(times):.4f} p95_ms={p95:.4f}")


@pytest.mark.perf
def test_changed_method(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "plugins" / "example"
    folder.mkdir(parents=True)
    path = folder / "panel.py"
    source = "class Panel:\n" + "".join(f"    def row_{i}(self):\n        return {i}\n" for i in range(500))
    write_text_keep_eol(path, source)
    module = types.ModuleType("plugins.example.panel")
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), vars(module))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(live_source, "trusted_path", lambda directory: directory == folder)
    info = {"system_services": {}, "reload_paths": {"panel.py": ["services"]}}
    monkeypatch.setattr(live_source, "bundled", lambda: {"example": info})
    for key in ("_sources", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("example", folder)
    callback = module.Panel().row_499
    commit, total = [], []
    prepare = getattr(live_source, "prepare_changes", None)
    for version in range(500, 535):
        write_text_keep_eol(path, source.replace("return 499", f"return {version}"))
        start = perf_counter()
        if prepare:
            prepare("example", folder, [path])
        ready = perf_counter()
        live_source.refresh("example", folder, [path], lambda: pytest.fail("unrelated service"))
        end = perf_counter()
        assert callback() == version
        assert live_source.reload_status("example")["definitions"] == 1
        if version >= 505:
            commit.append((end - ready) * 1000)
            total.append((end - start) * 1000)
    report("500 methods commit", commit)
    report("500 methods total", total)


@pytest.mark.perf
@pytest.mark.parametrize("peers", [0, 2048])
def test_one_host_capability(peers):
    reg = CapabilityRegistry()
    pools = [
        reg.build_pool(plugin=f"p-{i}", host=None, surface="tool", declared={"agent.read", f"service.p-{i}:get"})
        for i in range(peers)
    ]
    cid = "session.read"
    client = reg.build_pool(plugin="consumer", host=None, surface="tool", declared={cid})
    times = []
    for version in range(121):
        start = perf_counter()
        reg.register(cid, lambda _, *, v=version: v, surface="tool")
        assert client[cid] == version
        times.append((perf_counter() - start) * 1000)
    assert all(cid not in pool for pool in pools)
    report(f"host capability peers={peers}", times[-100:])
    reg.clear()


@pytest.mark.perf
def test_single_plugin_revocation(monkeypatch):
    reg = CapabilityRegistry()
    grants = {"session.write"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: grants)
    reg.register("session.write", lambda _: lambda: 1, surface="tool")
    peers = [
        reg.build_pool(plugin=f"p-{i}", host=None, surface="tool", declared=grants).branch("session.write")
        for i in range(2048)
    ]
    saved = peers[-1]["session.write"]
    times = []
    for _ in range(101):
        pool = reg.build_pool(plugin="target", host=None, surface="tool")
        branch = pool.branch("session.write")
        grants.clear()
        start = perf_counter()
        reg.invalidate_declared("target")
        times.append((perf_counter() - start) * 1000)
        assert not branch and not pool
        branch.close()
        grants.add("session.write")
    assert saved() == 1
    report("one revoke, 2048 unrelated branches", times[1:])
    start = perf_counter()
    reg.clear()
    print(f"clear_ms={(perf_counter() - start) * 1000:.2f}")
    assert not any(peers)
