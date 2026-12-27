"""试载插件的能力依赖必须在工具表提交、旧资源释放并解锁后才能启动。"""

import threading
from contextlib import ExitStack

from drifox_zero.capabilities.registry import CapabilityRegistry


def test_trial_waits_until_commit_and_cleanup_releases_old_before_new():
    reg = CapabilityRegistry()
    reg.register("session.read", lambda _: 1, surface="tool")
    calls = []

    def init(label):
        pool = reg.build_pool(surface="tool", host=None, plugin="a", declared={"session.read"})
        return pool.inject(["session.read"], lambda _: calls.append(label) or (lambda: calls.append("-" + label)))

    init("old")
    with ExitStack() as cleanup, reg.stage_reload("a", cleanup, surface="tool"):
        init("failed")
    with ExitStack() as cleanup, reg.stage_reload("a", cleanup, surface="tool") as publish:
        init("new")
        init("cancelled")()
        with publish():
            assert calls == ["old"]
    assert calls == ["old", "-old", "new"]
    reg.clear()
    assert calls[-1] == "-new" and not reg._effects


def test_revocation_during_trial_prevents_setup_even_if_regranted(monkeypatch):
    reg = CapabilityRegistry()
    permissions = {"session.read"}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    calls = []
    with ExitStack() as cleanup, reg.stage_reload("a", cleanup, surface="tool") as publish:
        pool = reg.build_pool(surface="tool", host=None, plugin="a")
        pool.inject(["session.read"], calls.append)
        reg.register("session.read", lambda _: 1, surface="tool")
        permissions.clear()
        reg.invalidate_declared("a")
        permissions.add("session.read")
        reg.invalidate_declared("a")
        with publish():
            pass
    assert not calls and not reg._effects


def test_dispose_during_background_setup_cleans_up_late_result():
    reg = CapabilityRegistry()
    pool = reg.build_pool(surface="tool", host=None, plugin="a", declared={"session.read"})
    started, resume = threading.Event(), threading.Event()
    calls = []

    def start(_):
        started.set()
        assert resume.wait(3)
        return lambda: calls.append("stop")

    pool.inject(["session.read"], start)
    thread = threading.Thread(target=lambda: reg.register("session.read", lambda _: 1, surface="tool"))
    thread.start()
    try:
        assert started.wait(3)
        reg.release_plugin("a")
    finally:
        resume.set()
        thread.join(3)
    assert calls == ["stop"] and not reg._effects
