"""受保护的工厂和包装器在真正执行时仍遵守原加载实例的许可。"""

import asyncio
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial

import pytest

from drifox_zero.capabilities.facets import ReadOnlyFacade
from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.fixture
def reg():
    registry = CapabilityRegistry()
    yield registry
    registry.clear()


def view(reg, value):
    reg.register("plugin.control", lambda _: value)
    return reg.build_pool(plugin="caller", surface="ui", host=None, declared={"plugin.control"})


@pytest.mark.parametrize("facade", [True, False])
async def test_async_factory_returns_revocable_actions(reg, facade):
    class API:
        def update(self):
            return 42

    api = API()
    result = ReadOnlyFacade(api, ("update",), "probe") if facade else {"update": api.update}

    async def factory():
        return result

    pool = view(reg, factory)
    controls = await pool["plugin.control"]()
    saved = controls.update if facade else controls["update"]
    assert saved() == 42
    reg.release_plugin("caller")
    with pytest.raises(CapabilityDenied, match="已卸载"):
        saved()


async def test_replaced_provider_cannot_deliver_old_factory_result(reg):
    started, resume = asyncio.Event(), asyncio.Event()

    async def factory():
        started.set()
        await resume.wait()
        return {"run": lambda: "old"}

    pool = view(reg, factory)
    task = asyncio.create_task(pool["plugin.control"]())
    await started.wait()
    view(reg, lambda: {"run": lambda: "new"})
    resume.set()
    with pytest.raises(CapabilityDenied, match="提供者已更换"):
        await task
    assert pool["plugin.control"]()["run"]() == "new"


@pytest.mark.parametrize("kind", ["sync_wrapper", "object", "partial"])
async def test_deferred_command_rechecks_before_coroutine_body(reg, kind):
    calls = []

    class Run:
        async def __call__(self):
            calls.append(1)

    action = Run()
    wrappers = {"sync_wrapper": lambda: action(), "object": action, "partial": partial(action)}
    pool = view(reg, lambda: {"run": wrappers[kind], "type": Run})
    api = pool["plugin.control"]()
    assert api["type"] is Run
    pending = api["run"]()
    assert inspect.isawaitable(pending)
    reg.release_plugin("caller")
    with pytest.raises(CapabilityDenied):
        await pending
    assert calls == []


async def test_sync_wrapped_factory_preserves_results_and_errors(reg):
    async def control(fail=False):
        if fail:
            raise ValueError("boom")
        return {"run": lambda: 5}

    pool = view(reg, lambda fail=False: control(fail))
    factory = pool["plugin.control"]
    with pytest.raises(ValueError, match="boom"):
        await factory(True)
    api = await factory()
    assert api["run"]() == 5
    reg.unregister("plugin.control")
    with pytest.raises(CapabilityDenied):
        api["run"]()


async def test_wrapper_cancelled_before_first_tick_closes_inner_coroutine(reg):
    async def run():
        pytest.fail("已取消的协程不该执行")

    inner = run()
    pool = view(reg, lambda: inner)
    task = asyncio.create_task(pool["plugin.control"]())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)  # 事件循环释放首拍取消回调持有的栈帧。
    assert inspect.getcoroutinestate(inner) == inspect.CORO_CLOSED


async def test_existing_task_is_not_replaced_or_cancelled(reg):
    task = asyncio.create_task(asyncio.sleep(0, result=42))
    pool = view(reg, lambda: task)
    assert pool["plugin.control"]() is task
    reg.release_plugin("caller")
    assert await task == 42


def test_revoke_while_waiting_for_provider_publication(reg, monkeypatch):
    attempted = threading.Event()
    lock = reg._lock
    calls = []

    class Gate:
        def __enter__(self):
            if threading.current_thread() is not threading.main_thread():
                attempted.set()
            lock.acquire()

        def __exit__(self, *_):
            lock.release()

    action = view(reg, lambda: {"run": lambda: calls.append("stale")})["plugin.control"]()["run"]
    reg.register("session.read", lambda _: "unrelated")
    monkeypatch.setattr(reg, "_lock", Gate())
    with ThreadPoolExecutor(1) as worker:
        with lock:
            future = worker.submit(action)
            assert attempted.wait(timeout=2)
            for grants in (set(), {"plugin.control"}):
                monkeypatch.setattr(reg, "resolve_declared", lambda _, grants=grants: grants)
                reg.invalidate_declared("caller")
        with pytest.raises(CapabilityDenied) as err:
            future.result(timeout=2)
    assert err.value.reason == "undeclared"
    assert not calls


@pytest.mark.parametrize("change", ["replace", "optional", "unrelated"])
def test_multi_dependency_rechecks_after_provider_reentry(reg, change):
    # 第二个工厂执行时首项已求值。刻意延后通知，不能靠 dirty 标志来掩盖混代。
    first, second, extra = "session.read", "session.write", "agent.read"
    pool = reg.build_pool(plugin="caller", surface="tool", host=None, declared=[first, second, extra, "model.config"])
    calls = []
    reg.register(first, lambda _: 1, surface="tool")

    with ExitStack() as notices:

        def provide(_):
            target = {"replace": first, "optional": extra, "unrelated": "model.config"}[change]
            with reg.registration_batch(cleanup=notices) as updates:
                updates.register(target, lambda _: 3, surface="tool")
            return 2

        reg.register(second, provide, surface="tool")
        pool.inject([first, second], lambda ready: calls.append(tuple(ready.values())), optional=extra)
        expected = {"replace": (3, 2), "optional": (1, 2, 3), "unrelated": (1, 2)}[change]
        assert calls == [expected]
    assert calls == [expected]


async def test_guarded_actions_preserve_call_style_and_signature(reg):
    calls = []

    class Reader:
        def sync(self, value):
            return value

        async def fetch(self, value):
            return value

    reader = Reader()

    @inspect.markcoroutinefunction
    def marked(value):
        calls.append(value)
        return reader.fetch(value)

    actions = {"read": reader.sync, "fetch": reader.fetch, "marked": marked, "partial": partial(reader.fetch, 7)}
    api = view(reg, lambda: actions)["plugin.control"]()
    for name, original in actions.items():
        assert inspect.iscoroutinefunction(api[name]) == inspect.iscoroutinefunction(original)
        assert inspect.signature(api[name]) == inspect.signature(original)
        assert inspect.unwrap(api[name]) is original
    assert api["read"](5) == 5
    assert await api["fetch"](6) == 6
    assert await api["partial"]() == 7
    pending = api["marked"](8)
    assert not calls
    reg.release_plugin("caller")
    with pytest.raises(CapabilityDenied):
        await pending
    assert not calls
